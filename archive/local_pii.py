"""Optional local NER in an idle-expiring CPU subprocess. The main app never imports ONNX."""
import json
import os
from pathlib import Path
import select
import subprocess
import sys
import threading


ROOT = Path("/opt/hk-pii")
LABELS = {"NAME":"person", "ADDRESS":"address", "ZIPCODE":"address", "EMAIL":"email",
          "PHONE":"phone", "RRN":"rrn", "SECRET":"secret"}
MODEL_TYPES = (set(LABELS.values()) - {"secret"}) | {"password","token"}
_lock = threading.Lock()
_child = None


class DetectorUnavailable(RuntimeError):
    pass


def installed():
    return all((ROOT / p).exists() for p in ("lib", "model_int8.onnx", "tokenizer.json", "config.json"))


def _close():
    global _child
    if _child:
        _child.kill()
        _child.wait()
        _child.stdin.close()
        _child.stdout.close()
        _child = None


def stop():
    with _lock:
        _close()


def spans(text):
    global _child
    with _lock:
        for attempt in range(2):
            try:
                if _child is None or _child.poll() is not None:
                    _close()
                    _child = subprocess.Popen([sys.executable,"-I",__file__],stdin=subprocess.PIPE,
                        stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,text=True,encoding="utf-8",
                        env={"PATH":os.defpath,"TOKENIZERS_PARALLELISM":"false","OMP_NUM_THREADS":"1",
                             "OPENBLAS_NUM_THREADS":"1","PYTHONIOENCODING":"utf-8"})
                _child.stdin.write(json.dumps(text,ensure_ascii=False)+"\n")
                _child.stdin.flush()
                if not select.select([_child.stdout],[],[],60)[0]:
                    raise TimeoutError
                line=_child.stdout.readline()
                if line:
                    return json.loads(line)
                raise BrokenPipeError
            except (OSError,ValueError):
                _close()
    raise DetectorUnavailable("로컬 개인정보 모델 검사에 실패했습니다. 확장 설치 및 CPU 호환성을 확인하세요.")


def worker():
    sys.path.insert(0,str(ROOT/"lib"))
    import numpy as np
    import onnxruntime as ort
    from tokenizers import Tokenizer

    tokenizer=Tokenizer.from_file(str(ROOT/"tokenizer.json"))
    tokenizer.enable_truncation(max_length=512,stride=40)
    labels=json.loads((ROOT/"config.json").read_text())["id2label"]
    opts=ort.SessionOptions()
    opts.intra_op_num_threads=opts.inter_op_num_threads=1
    session=ort.InferenceSession(str(ROOT/"model_int8.onnx"),opts,providers=["CPUExecutionProvider"])
    while select.select([sys.stdin],[],[],10)[0]:
        line=sys.stdin.readline()
        if not line:
            break
        encoded=tokenizer.encode(json.loads(line))
        found=set()
        for window in [encoded,*encoded.overflowing]:
            logits=session.run(None,{"input_ids":np.array([window.ids],dtype=np.int64),
                "attention_mask":np.array([window.attention_mask],dtype=np.int64)})[0]
            current=None
            for (start,end),number in zip(window.offsets,logits[0].argmax(axis=-1)):
                bio,_,label=labels[str(number)].partition("-")
                kind=LABELS.get(label)
                if kind and end>start and bio=="I" and current and current[0]==kind:
                    current=(kind,current[1],end)
                else:
                    if current:
                        found.add(current)
                    current=(kind,start,end) if kind and end>start else None
            if current:
                found.add(current)
        print(json.dumps(sorted(found)),flush=True)


if __name__=="__main__":
    worker()
