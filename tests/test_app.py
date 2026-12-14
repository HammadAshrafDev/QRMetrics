import numpy as np

from helpers import make_code, upload


def analyze(client, image, **extra):
    info = upload(client, image)
    body = {"image_id": info["image_id"], "kind": "box",
            "points": [[0, 0], [info["width"] - 1, info["height"] - 1]], **extra}
    res = client.post("/api/analyze", json=body)
    assert res.status_code == 200, res.get_json()
    return res.get_json()


def test_clean_ean13_decodes_and_passes(client):
    run = analyze(client, make_code())
    assert run["verdict"]["title"] == "Decodes"
    assert "0275463030325" in [d["text"] for d in run["decoded_values"]]
    read = next(c for c in run["verdict"]["checks"] if c["key"] == "content")
    assert read["status"] == "good"


def test_pure_barcode_does_not_pass_on_blank_image(client):
    blank = np.full((200, 300, 3), 210, np.uint8)
    run = analyze(client, blank, is_pure=True)
    assert run["success_count"] == 0
    assert run["verdict"]["title"] == "Does not decode"


def test_expected_content_must_match_exactly(client):
    std = {"mode": "custom", "name": "t", "min_ppm": 1, "max_sigma": 2, "expected_text": "0275463030326"}
    run = analyze(client, make_code(), standard=std)
    content = next(c for c in run["verdict"]["checks"] if c["key"] == "content")
    assert content["status"] == "bad"
    assert run["verdict"]["meets_standard"] is False


def test_straighten_runs_one_pass_per_treatment(client):
    run = analyze(client, make_code(), orientation="straighten")
    assert {a["angle"] for a in run["attempts"]} == {"straightened"}


def test_decoder_catalog_and_comparison(client, app_module):
    items = client.get("/api/decoders").get_json()["items"]
    keys = {d["key"]: d for d in items}
    assert keys["zxingcpp"]["available"]
    chosen = [k for k in ("zxingcpp", "zbar", "opencv_barcode") if keys[k]["available"]]
    run = analyze(client, make_code(), decoders=chosen)
    assert [lib["key"] for lib in run["libraries"]] == chosen
    assert run["libraries"][0]["passed"] > 0


def test_report_renders(client):
    run = analyze(client, make_code())
    res = client.get(f"/api/report/{run['run_id']}")
    assert res.status_code == 200
    assert b"Gap to the standard" in res.data


def test_writes_need_the_app_header(app_module):
    plain = app_module.app.test_client()
    res = plain.post("/api/verdict", json={})
    assert res.status_code == 403


def test_rejects_non_images(client):
    from io import BytesIO
    res = client.post("/api/upload", data={"image": (BytesIO(b"not an image"), "x.png")},
                      content_type="multipart/form-data")
    assert res.status_code == 400


def test_security_headers(client):
    res = client.get("/")
    assert "frame-ancestors 'none'" in res.headers["Content-Security-Policy"]
    assert res.headers["X-Content-Type-Options"] == "nosniff"
