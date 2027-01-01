"""API 集成测试：六步全流程 + 新增能力（批量校验/上传校验/会话数据）"""
import io


def test_meta(client):
    meta = client.get("/api/meta").json()
    assert meta["mode"] in ("mock", "qwen")
    assert {p["key"] for p in meta["platforms"]} == {"amazon", "aliexpress", "tiktok_shop", "shopify"}


def test_full_flow(client):
    # 1. 录入
    pid = client.post("/api/products/sample/bottle").json()["id"]
    # 2. 结构化
    r = client.post(f"/api/products/{pid}/structure").json()
    assert r["product"]["pim"]["attributes"]["material"] == "Stainless Steel"
    assert r["images"]["main"].startswith(f"/data/uploads/{pid}/images/")
    # 3. 生成 4 平台 × 2 语言
    ls = client.post(f"/api/products/{pid}/generate",
                     data={"platforms": ["amazon", "aliexpress", "tiktok_shop", "shopify"],
                           "languages": ["en", "es"]}).json()["listings"]
    assert len(ls) == 8
    # 4. 校验：亚马逊应全过；速卖通 mock 稿含促销词应违规且可自动改写
    amz = next(l for l in ls if l["platform"] == "amazon" and l["language"] == "en")
    assert client.get(f"/api/listings/{amz['id']}/validate").json()["passed"]
    alx = next(l for l in ls if l["platform"] == "aliexpress" and l["language"] == "en")
    assert not client.get(f"/api/listings/{alx['id']}/validate").json()["passed"]
    fix = client.post(f"/api/listings/{alx['id']}/autofix").json()
    assert fix["report"]["passed"]
    # 批量校验矩阵
    va = client.post(f"/api/products/{pid}/validate_all").json()
    assert len(va["items"]) == 8 and all("passed" in i for i in va["items"])
    # 5. 审核（改稿 + 放行）
    client.put(f"/api/listings/{amz['id']}", data={"title": amz["title"] + " (Edited)"})
    for l in ls:
        if l["language"] == "en":
            client.post(f"/api/listings/{l['id']}/approve")
    detail = client.get(f"/api/products/{pid}").json()
    assert detail["counts"]["approved"] == 4
    # 6. 上架
    tasks = client.post(f"/api/products/{pid}/publish").json()["tasks"]
    assert len(tasks) == 4 and all(t["status"] == "success" for t in tasks)
    assert client.get(f"/api/products/{pid}").json()["status"] == "published"
    # 未放行不可上架（新商品）
    pid2 = client.post("/api/products/sample/earbuds").json()["id"]
    client.post(f"/api/products/{pid2}/structure")
    client.post(f"/api/products/{pid2}/generate", data={"platforms": "amazon", "languages": "en"})
    assert client.post(f"/api/products/{pid2}/publish").status_code == 400


def test_upload_validation(client):
    r = client.post("/api/products", data={"name": "t"},
                    files={"image": ("a.txt", io.BytesIO(b"x"), "text/plain")})
    assert r.status_code == 400  # 非图片拒绝
    png = io.BytesIO(base64_png())
    r = client.post("/api/products", data={"name": "自定义商品", "features": "防漏;便携"},
                    files={"image": ("a.png", png, "image/png")})
    assert r.status_code == 200
    assert r.json()["image_path"]  # 落盘成功


def test_generate_is_idempotent(client):
    """重复生成不翻倍（v1.2 R1 回归）"""
    pid = client.post("/api/products/sample/feeder").json()["id"]
    client.post(f"/api/products/{pid}/structure")
    data = {"platforms": ["amazon", "tiktok_shop"], "languages": ["en"]}
    client.post(f"/api/products/{pid}/generate", data=data)
    client.post(f"/api/products/{pid}/generate", data=data)  # 第二次生成
    listings = client.get(f"/api/products/{pid}/listings").json()
    assert len(listings) == 2  # 而非 4


def test_publish_twice_rejected(client, structured_bottle):
    """已全部上架后重复发布应 400（没有新的已放行物料）"""
    pid = structured_bottle
    data = {"platforms": ["amazon"], "languages": ["en"]}
    ls = client.post(f"/api/products/{pid}/generate", data=data).json()["listings"]
    client.post(f"/api/listings/{ls[0]['id']}/approve")
    assert client.post(f"/api/products/{pid}/publish").status_code == 200
    assert client.post(f"/api/products/{pid}/publish").status_code == 400


def test_approve_reject_unknown_listing_returns_404(client):
    """放行/驳回不存在的 Listing 返回 404，与校验/改稿/自动改写口径一致（不再 200 null）"""
    assert client.post("/api/listings/99999/approve").status_code == 404
    assert client.post("/api/listings/99999/reject").status_code == 404


def test_generate_rejects_unknown_platform(client, structured_bottle):
    """不支持的平台入参返回 400，不再落到生成器抛 KeyError 变成 500"""
    r = client.post(f"/api/products/{structured_bottle}/generate",
                    data={"platforms": "nope_platform", "languages": "en"})
    assert r.status_code == 400
    assert "不支持的平台" in r.json()["detail"]


def test_publish_partial_failure_keeps_product_not_published(client, structured_bottle, monkeypatch):
    """批量上架部分失败：失败物料保留 approved 待重试，商品不汇总标记为已上架"""
    import app.main as main
    pid = structured_bottle
    ls = client.post(f"/api/products/{pid}/generate",
                     data={"platforms": ["amazon", "aliexpress"], "languages": ["en"]}).json()["listings"]
    for l in ls:
        client.post(f"/api/listings/{l['id']}/approve")

    def flaky(p, l):
        if l["platform"] == "aliexpress":
            return False, "模拟平台限流"
        return True, "上架成功"
    monkeypatch.setattr(main, "fake_adapter_publish", flaky)

    r = client.post(f"/api/products/{pid}/publish").json()
    failed = [t for t in r["tasks"] if t["status"] == "failed"]
    assert len(failed) == 1
    product = client.get(f"/api/products/{pid}").json()
    assert product["status"] != "published"  # 部分失败不汇总为已上架
    alx = next(l for l in ls if l["platform"] == "aliexpress")
    fresh = next(x for x in client.get(f"/api/products/{pid}/listings").json() if x["id"] == alx["id"])
    assert fresh["status"] == "approved"  # 失败物料留待重试


def test_publish_adapter_exception_recorded_and_batch_continues(client, structured_bottle, monkeypatch):
    """适配器抛异常（网络超时/限流）不拖垮整批：异常如实记为 failed 任务，其余物料照常上架，商品不汇总为已上架"""
    import app.main as main
    pid = structured_bottle
    ls = client.post(f"/api/products/{pid}/generate",
                     data={"platforms": ["amazon", "aliexpress"], "languages": ["en"]}).json()["listings"]
    for l in ls:
        client.post(f"/api/listings/{l['id']}/approve")

    def boom(p, l):
        if l["platform"] == "aliexpress":
            raise RuntimeError("platform timeout")
        return True, "上架成功"
    monkeypatch.setattr(main, "fake_adapter_publish", boom)

    r = client.post(f"/api/products/{pid}/publish").json()
    failed = [t for t in r["tasks"] if t["status"] == "failed"]
    succeeded = [t for t in r["tasks"] if t["status"] == "success"]
    assert len(failed) == 1 and len(succeeded) == 1
    assert "RuntimeError" in failed[0]["message"] and "platform timeout" in failed[0]["message"]
    assert r["summary"] == {"total": 2, "success": 1, "failed": 1}
    product = client.get(f"/api/products/{pid}").json()
    assert product["status"] != "published"  # 部分失败不汇总为已上架
    alx = next(l for l in ls if l["platform"] == "aliexpress")
    fresh = next(x for x in client.get(f"/api/products/{pid}/listings").json() if x["id"] == alx["id"])
    assert fresh["status"] == "approved"  # 失败物料留待重试


def test_upload_filename_traversal_blocked(client, tmp_path):
    """路径穿越文件名被净化（v1.2 R2 安全回归）"""
    r = client.post("/api/products", data={"name": "t"},
                    files={"image": ("../../evil.png", io.BytesIO(base64_png()), "image/png")})
    assert r.status_code == 200
    saved = r.json()["image_path"].replace("\\", "/")
    assert saved.endswith("evil.png") and "/raw/" in saved      # 落在 raw 目录内
    assert "../" not in saved.split("/raw/")[-1]                # 无路径成分
    client.delete(f"/api/products/{r.json()['id']}")


def test_delete_cascades(client):
    """删除商品级联清空物料与任务（v1.3 T5）"""
    pid = client.post("/api/products/sample/earbuds").json()["id"]
    client.post(f"/api/products/{pid}/structure")
    client.post(f"/api/products/{pid}/generate", data={"platforms": "amazon", "languages": "en"})
    assert len(client.get(f"/api/products/{pid}/listings").json()) == 1
    assert client.delete(f"/api/products/{pid}").status_code == 200
    assert client.get(f"/api/products/{pid}").status_code == 404
    assert client.get(f"/api/products/{pid}/listings").json() == []
    assert client.get(f"/api/products/{pid}/tasks").json() == []


def test_autofix_log_persisted(client, structured_bottle):
    """自动改写日志并入校验报告落库（v1.3 T2 审计留痕）"""
    pid = structured_bottle
    data = {"platforms": ["aliexpress"], "languages": ["en"]}
    ls = client.post(f"/api/products/{pid}/generate", data=data).json()["listings"]
    fix = client.post(f"/api/listings/{ls[0]['id']}/autofix").json()
    assert fix["fix_log"]["fixed"]
    # 落库：重新拉取 listing，validation 报告内含 last_autofix
    l = next(x for x in client.get(f"/api/products/{pid}/listings").json() if x["id"] == ls[0]["id"])
    assert l["validation"]["last_autofix"]["fixed"]
    assert l["validation"]["last_autofix"]["at"]
    assert l["validation"]["ruleset_version"] == "v1.3.0"
    # 重新校验后留痕仍在（报告重建不丢审计字段）
    client.get(f"/api/listings/{ls[0]['id']}/validate")
    l2 = next(x for x in client.get(f"/api/products/{pid}/listings").json() if x["id"] == ls[0]["id"])
    assert l2["validation"]["last_autofix"]["fixed"]


def test_autofix_persists_pim_attrs(client):
    """autofill_attr 补齐的 PIM 默认属性随 autofix 回写落库（回归：改写后重读仍是旧 PIM）"""
    import app.database as db
    r = client.post("/api/products", data={"name": "测试保温杯", "features": "保温;便携"})
    assert r.status_code == 200
    pid = r.json()["id"]
    pim = {"product_name": "测试保温杯", "category_en": "Insulated Water Bottle",
           "attributes": {"category": "Insulated Water Bottle"},
           "keywords": ["insulated water bottle"], "selling_points": ["Keeps warm"],
           "use_scenarios": ["travel"]}
    db.update_product(pid, pim=pim, status="structured")
    ls = client.post(f"/api/products/{pid}/generate",
                     data={"platforms": ["aliexpress"], "languages": ["en"]}).json()["listings"]
    client.post(f"/api/listings/{ls[0]['id']}/autofix")
    p2 = db.get_product(pid)
    assert p2["pim"]["attributes"].get("material")
    assert p2["pim"]["attributes"].get("color")


def test_export_csv(client, structured_bottle):
    """物料导出 CSV：行数/表头/逗号换行转义/UTF-8 BOM（v1.4 F1）"""
    import csv
    import io
    pid = structured_bottle
    data = {"platforms": ["amazon"], "languages": ["en"]}
    ls = client.post(f"/api/products/{pid}/generate", data=data).json()["listings"]
    # 注入含逗号与换行的标题，验证 CSV 转义
    tricky = '标题,带"引号"和\n换行'
    client.put(f"/api/listings/{ls[0]['id']}", data={"title": tricky})
    r = client.get(f"/api/products/{pid}/export")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/csv")
    assert r.content.startswith(b"\xef\xbb\xbf")  # UTF-8 BOM（Excel 中文兼容）
    rows = list(csv.reader(io.StringIO(r.content.decode("utf-8-sig"))))
    assert rows[0][:5] == ["商品", "平台", "语言", "状态", "标题"]
    assert len(rows) == 2  # 表头 + 1 条物料
    assert rows[1][4] == tricky  # 逗号/换行/引号被正确转义还原
    assert rows[1][8] == "v1.3.0"  # 规则库版本随报告导出


def test_500_hides_internal_details(client, monkeypatch):
    """500 对外通用文案，详情仅入日志；DEBUG 模式保留细节（v1.4 F3）"""
    import app.main as main
    from fastapi.testclient import TestClient

    # 常规模式：不泄露异常细节
    with TestClient(main.app, raise_server_exceptions=False) as c:
        monkeypatch.setattr(main.db, "get_product", lambda pid: (_ for _ in ()).throw(RuntimeError("D:\\secret\\path 泄露")))
        r = c.get("/api/products/999")
        assert r.status_code == 500
        assert "D:\\secret\\path" not in r.text
        assert "服务器内部错误" in r.json()["detail"]
    # DEBUG 模式：保留细节便于联调
    monkeypatch.setenv("LISTINGFORGE_DEBUG", "1")
    with TestClient(main.app, raise_server_exceptions=False) as c2:
        r2 = c2.get("/api/products/999")
        assert "RuntimeError" in r2.json()["detail"]
    monkeypatch.delenv("LISTINGFORGE_DEBUG")


def base64_png() -> bytes:
    import base64
    # 1x1 白色 PNG
    return base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")


def test_session_restore_data(client):
    """前端刷新恢复所需数据齐备：列表 / 详情含 counts 与 images"""
    pid = client.post("/api/products/sample/feeder").json()["id"]
    client.post(f"/api/products/{pid}/structure")
    products = client.get("/api/products").json()
    assert len(products) == 1
    detail = client.get(f"/api/products/{pid}").json()
    assert detail["counts"]["listings"] == 0
    assert detail["images"]["main"].endswith("main_white.jpg")
