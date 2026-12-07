# syntax=docker/dockerfile:1
FROM python:3.13-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7 AS pack
RUN printf '%s\n' \
    'onnxruntime==1.23.2 --hash=sha256:8bace4e0d46480fbeeb7bbe1ffe1f080e6663a42d1086ff95c1551f2d39e7872' \
    'numpy==2.2.6 --hash=sha256:1bc23a79bfabc5d056d106f9befb8d50c31ced2fbc70eedb8155aec74a45798f' \
    'tokenizers==0.21.4 --hash=sha256:51b7eabb104f46c1c50b486520555715457ae833d5aee9ff6ae853d1130506ff' >/tmp/wheels && \
    pip install --no-cache-dir --no-compile --only-binary=:all: --no-deps --require-hashes -t /pack/lib -r /tmp/wheels
ARG MODEL=https://huggingface.co/atonlee/koelectra-ko-pii-ner/resolve/1e75c01e707232401883cf364151bbe2e560c708
ADD --checksum=sha256:53cd2da73867d0a66ea2bec70b582d164115803788438bd63fd8a9ed365868e7 ${MODEL}/onnx/model_int8.onnx /pack/model_int8.onnx
ADD --checksum=sha256:9bc85a2412ae3694bffac69cb152a9aafd59fd0357e540a343fa9daa62099c38 ${MODEL}/onnx/tokenizer.json /pack/tokenizer.json
ADD --checksum=sha256:65b1c2e17c4eb6d4f5be29e4374784a03c7b886229af948757e55f3b79444a23 ${MODEL}/config.json /pack/config.json
ADD --checksum=sha256:fdf555f378262369d4f6477e3f2f7a07d4b4404bcbbc65e88c73031c92f21597 ${MODEL}/README.md /pack/MODEL.md
RUN cp /usr/share/common-licenses/Apache-2.0 /pack/MODEL-LICENSE && chmod -R a+rX /pack
FROM scratch
COPY --from=pack /pack/ /
