import cv2
import numpy as np
import zxingcpp


def make_code(fmt="EAN13", text="0275463030325", scale=4, blur=0.0, quiet=40):
    """A clean synthetic code, optionally blurred, on a white margin."""
    code = zxingcpp.create_barcode(text, getattr(zxingcpp.BarcodeFormat, fmt))
    img = np.array(zxingcpp.write_barcode_to_image(code, scale=scale, add_quiet_zones=False)).astype(np.uint8)
    if img.shape[0] < 20:  # 1D codes come out one row high
        img = np.tile(img[:1], (img.shape[1] // 3, 1))
    img = cv2.copyMakeBorder(img, quiet, quiet, quiet, quiet, cv2.BORDER_CONSTANT, value=255)
    if blur:
        img = cv2.GaussianBlur(img, (0, 0), blur)
    return cv2.cvtColor(img, cv2.COLOR_GRAY2BGR)


def upload(client, image, name="test.png"):
    from io import BytesIO
    ok, png = cv2.imencode(".png", image)
    res = client.post("/api/upload", data={"image": (BytesIO(png.tobytes()), name)},
                      content_type="multipart/form-data")
    assert res.status_code == 200, res.get_json()
    return res.get_json()
