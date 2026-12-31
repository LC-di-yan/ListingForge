"""规则引擎单元测试：校验 + 自动改写"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import imaging, rules_engine

ASSETS = Path(__file__).resolve().parent.parent / "assets"


def test_registry_covers_all_declared_types():
    """注册表覆盖规则库中声明的全部规则类型与修复钩子（v1.4 F2 结构回归）"""
    declared_types, declared_fixes = set(), set()
    for p in rules_engine.PLATFORMS:
        for r in rules_engine.load_rules(p)["rules"]:
            declared_types.add(r["type"])
            if r.get("fix"):
                declared_fixes.add(r["fix"])
    assert declared_types <= set(rules_engine.CHECKS), declared_types - set(rules_engine.CHECKS)
    assert declared_fixes <= set(rules_engine.FIXES), declared_fixes - set(rules_engine.FIXES)


def base_listing():
    return {
        "title": "Insulated Water Bottle Stainless Steel Classic Black with Smart LED temperature display for travel",
        "bullets": ["A" * 100, "B" * 100, "C" * 100, "D" * 100, "E" * 100],
        "description": "x" * 300,
        "seo_meta": "m" * 140,
    }


def test_clean_amazon_listing_passes(tmp_path):
    main = imaging.make_white_bg(ASSETS / "sample_bottle.png", tmp_path / "main.jpg")
    report = rules_engine.validate("amazon", base_listing(), main, {"attributes": {}, "keywords": []})
    assert report["passed"], [c for c in report["checks"] if c["status"] == "fail"]
    assert len(report["checks"]) == 10  # v1.2: 新增 title_keywords 规则


def test_keyword_hits_rule():
    pim = {"keywords": ["insulated water bottle", "thermos", "travel mug"]}
    l = base_listing()
    l["title"] = "Insulated Water Bottle Stainless Steel thermos for travel"
    check = next(c for c in rules_engine.validate("amazon", l, "", pim)["checks"]
                 if c["id"] == "title_keywords")
    assert check["status"] == "pass" and "命中 2/3" in check["observed"]
    l["title"] = "Completely unrelated product title text"
    check = next(c for c in rules_engine.validate("amazon", l, "", pim)["checks"]
                 if c["id"] == "title_keywords")
    assert check["status"] == "warn"  # warn 级：不影响 passed，但提示布局


def test_word_boundary_truncation_everywhere():
    l = base_listing()
    l["title"] = "word " * 80
    fixed, _ = rules_engine.autofix("amazon", l, "", None)
    assert len(fixed["title"]) <= 200 and not fixed["title"].endswith("wor")
    l2 = base_listing()
    l2["bullets"] = ["alpha " * 80]  # 400 字符，规则上限 240
    fixed2, log2 = rules_engine.autofix("amazon", l2, "", None)
    assert len(fixed2["bullets"][0]) <= 240
    assert not fixed2["bullets"][0].endswith("alp")
    assert any(f["rule"] == "bullets_length" for f in log2["fixed"])


def test_banned_word_detected_and_autofixed():
    l = base_listing()
    l["title"] = "Hot Sale Best Insulated Water Bottle #1 Free Shipping"
    report = rules_engine.validate("amazon", l, "", None)
    banned = next(c for c in report["checks"] if c["id"] == "title_banned")
    assert banned["status"] == "fail" and "Hot Sale" in banned["observed"]
    fixed, fix_log = rules_engine.autofix("amazon", l, "", None)
    assert any(f["rule"] == "title_banned" for f in fix_log["fixed"])
    assert "hot sale" not in fixed["title"].lower() and "#1" not in fixed["title"]
    assert rules_engine.validate("amazon", fixed, "", None)["checks"][1]["status"] == "pass"


def test_title_truncation_at_word_boundary():
    l = base_listing()
    l["title"] = "word " * 80  # 400 字符
    fixed, fix_log = rules_engine.autofix("amazon", l, "", None)
    assert len(fixed["title"]) <= 200
    assert not fixed["title"].endswith("wor")  # 不留半个词
    assert any(f["rule"] == "title_length" for f in fix_log["fixed"])


def test_bullets_count_autofix():
    l = base_listing()
    l["bullets"] = ["only one"]
    fixed, fix_log = rules_engine.autofix("amazon", l, "", None)
    assert len(fixed["bullets"]) == 5
    assert any(f["rule"] == "bullets_count" for f in fix_log["fixed"])


def test_autofix_tolerates_null_listing_fields():
    """标题/五点/描述/SEO 为 null（真实模型 JSON 可能返回）时改写钩子兜底，不抛 TypeError"""
    null_listing = {"title": None, "bullets": None, "description": None, "seo_meta": None}
    fixed, _ = rules_engine.autofix("amazon", null_listing, "", None)
    assert isinstance(fixed["bullets"], list) and fixed["description"]
    fixed_shop, _ = rules_engine.autofix("shopify", null_listing, "", None)
    assert fixed_shop["seo_meta"]


def test_aliexpress_attr_required():
    l = base_listing()
    report = rules_engine.validate("aliexpress", l, "", None)
    attr = next(c for c in report["checks"] if c["id"] == "attr_required")
    assert attr["status"] == "fail"
    fixed, _ = rules_engine.autofix("aliexpress", l, "", {"attributes": {"material": "Steel"}})
    assert fixed is not None  # autofill_attr 直接改 pim（返回后由调用方持久化）


def test_raw_non_white_image_is_rejected(tmp_path):
    """规则引擎真能拦截：原始渐变底照片（未过图片管线）应被白底规则拦下（v1.3 T5）"""
    raw = ASSETS / "sample_bottle.png"  # 浅灰渐变背景的产品照
    report = rules_engine.validate("amazon", base_listing(), raw, None)
    white = next(c for c in report["checks"] if c["id"] == "image_white_bg")
    assert white["status"] == "fail"
    assert not report["passed"]


def test_report_carries_ruleset_version_and_time(tmp_path):
    """版本随规则库文件走 + 校验时间戳（v1.3 T1/T3 审计字段）"""
    import json
    import shutil
    rules_dir = Path(rules_engine.RULES_DIR)
    backup = rules_dir / "tiktok_shop.backup.json"
    shutil.copy(rules_dir / "tiktok_shop.json", backup)
    try:
        report = rules_engine.validate("tiktok_shop", base_listing(), "", None)
        assert report["ruleset_version"] == "v1.3.0"
        assert report["validated_at"]  # ISO 时间戳
        data = json.loads((rules_dir / "tiktok_shop.json").read_text(encoding="utf-8"))
        data["version"] = "v9.9.9-test"
        (rules_dir / "tiktok_shop.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        report2 = rules_engine.validate("tiktok_shop", base_listing(), "", None)
        assert report2["ruleset_version"] == "v9.9.9-test"  # 热加载生效
    finally:
        shutil.move(backup, rules_dir / "tiktok_shop.json")
        rules_engine._RULE_CACHE.pop("tiktok_shop", None)


def test_image_rules_measure_real_pixels(tmp_path):
    main = imaging.make_white_bg(ASSETS / "sample_bottle.png", tmp_path / "main.jpg")
    report = rules_engine.validate("amazon", base_listing(), main, None)
    for cid in ("image_ratio", "image_white_bg", "image_min_px"):
        check = next(c for c in report["checks"] if c["id"] == cid)
        assert check["status"] == "pass", check


def test_rules_hot_reload(tmp_path):
    """修改规则 JSON 后无需重启即生效"""
    import json
    import shutil
    rules_dir = Path(rules_engine.RULES_DIR)
    backup = rules_dir / "shopify.backup.json"
    shutil.copy(rules_dir / "shopify.json", backup)
    try:
        data = json.loads((rules_dir / "shopify.json").read_text(encoding="utf-8"))
        data["rules"].append({"id": "dummy_rule", "field": "title", "type": "length_max",
                              "max": 10, "severity": "error", "name": "临时规则"})
        (rules_dir / "shopify.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        report = rules_engine.validate("shopify", base_listing(), "", None)
        assert any(c["id"] == "dummy_rule" for c in report["checks"])
    finally:
        shutil.move(backup, rules_dir / "shopify.json")
        rules_engine._RULE_CACHE.pop("shopify", None)


def test_null_keywords_and_attributes_do_not_crash():
    """pim 中 keywords/attributes 为 null（真实模型 JSON 可能返回）时按空处理，校验不抛异常"""
    report = rules_engine.validate("amazon", base_listing(), "", {"keywords": None})
    kw = next(c for c in report["checks"] if c["id"] == "title_keywords")
    assert kw["status"] == "warn"  # 0 命中，按 warn 提示而非崩溃
    report = rules_engine.validate("aliexpress", base_listing(), "", {"attributes": None})
    attr = next(c for c in report["checks"] if c["id"] == "attr_required")
    assert attr["status"] == "fail"  # 属性缺失如实报缺失，不抛 AttributeError


def test_abnormal_type_keywords_and_attributes_do_not_crash():
    """attributes/keywords 为数组/数字等异常类型（模型 JSON 类型漂移）时按空兜底，不抛 AttributeError/TypeError"""
    report = rules_engine.validate("aliexpress", base_listing(), "", {"attributes": ["material", "color"]})
    attr = next(c for c in report["checks"] if c["id"] == "attr_required")
    assert attr["status"] == "fail"  # 属性缺失如实报缺失
    report = rules_engine.validate("amazon", base_listing(), "", {"keywords": 123})
    kw = next(c for c in report["checks"] if c["id"] == "title_keywords")
    assert kw["status"] == "warn"  # 0 命中，按 warn 提示而非崩溃
    report = rules_engine.validate("amazon", base_listing(), "", {"keywords": ["thermos", 42]})
    kw = next(c for c in report["checks"] if c["id"] == "title_keywords")
    assert kw["status"] in ("pass", "warn")
    # autofill_attr 钩子对异常类型 attributes 同样兜底，不抛 AttributeError
    fixed, _ = rules_engine.autofix("aliexpress", base_listing(), "", {"attributes": ["material"]})
    assert fixed is not None


def test_listing_field_abnormal_types_do_not_crash():
    """标题/五点/描述/SEO 为数字/列表等异常类型（模型 JSON 类型漂移）时按字符串兜底，校验不抛 TypeError/AttributeError"""
    malformed = {"title": 12345, "bullets": [1, 2, 3], "description": 999, "seo_meta": ["meta"]}
    for plat in rules_engine.PLATFORMS:
        report = rules_engine.validate(plat, malformed, "", {"attributes": None, "keywords": None})
        assert len(report["checks"]) == len(rules_engine.load_rules(plat)["rules"])
        # 异常类型归一为字符串后，五点数量/长度如实计数，规则结论可由校验报告读出而非崩溃
        assert all(c["status"] in ("pass", "fail", "warn") for c in report["checks"])


def test_autofill_attr_default_category_uses_english_category():
    """attributes 缺失时兜底类目优先取 category_en（英文类目），不再误用原始中文类目字段"""
    pim = {"category_en": "Insulated Water Bottle", "attributes": {}}
    fixed, _ = rules_engine.autofix("aliexpress", base_listing(), "", pim)
    assert pim["attributes"]["category"] == "Insulated Water Bottle"
