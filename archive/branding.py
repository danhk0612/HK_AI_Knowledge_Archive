from io import BytesIO

from PIL import Image, ImageOps
from werkzeug.exceptions import BadRequest


LIMIT = 2 * 1024 * 1024
VERSIONS = "(SELECT json_object_agg(kind,revision) FROM site_brand) AS brand"


def read_brand(upload, kind):
    if not upload or not upload.filename:
        raise BadRequest("이미지 파일을 선택하세요.")
    data = upload.stream.read(LIMIT + 1)
    if len(data) > LIMIT:
        raise BadRequest("2 MiB 이하의 이미지를 선택하세요.")
    try:
        with Image.open(BytesIO(data), formats=("PNG", "JPEG", "WEBP", "ICO")) as image:
            if image.width * image.height > 4_194_304:
                raise BadRequest("이미지 크기는 4,194,304픽셀 이하여야 합니다.")
            image = ImageOps.exif_transpose(image).convert("RGBA")
            if kind == "favicon":
                image = ImageOps.pad(image, (64, 64), Image.Resampling.LANCZOS, color=(0,0,0,0))
            else:
                image.thumbnail((640, 192), Image.Resampling.LANCZOS)
            image.info.clear()
            output = BytesIO()
            image.save(output, "PNG")
            return output.getvalue()
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        raise BadRequest("읽을 수 있는 PNG, JPEG, WebP 또는 ICO 이미지를 선택하세요.")
