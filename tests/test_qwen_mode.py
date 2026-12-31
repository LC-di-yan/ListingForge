"""qwen 实时模式单元测试（mock 传输层，无需真实 API Key）"""
import json
import sys
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import generator


def fake_dashscope(content: str, capture: dict | None = None):
    """构造 httpx.post 替身，返回固定 content"""

    def _post(url, headers=None, json=None, timeout=None):
        if capture is not None:
            capture.update(url=url, headers=headers, payload=json)
        class _R:
            def raise_for_status(self):
                pass

            def json(self):
                return {"choices": [{"message": {"content": content}}]}
        return _R()

    return _post


def test_extract_json_tolerates_markdown_fence():
    text = '好的，结果如下：```json\n{"title": "X", "bullets": ["a"]}\n```\n以上。'
    assert generator._extract_json(text) == {"title": "X", "bullets": ["a"]}


def test_dashscope_chat_builds_vl_message(monkeypatch):
    capture: dict = {}
    monkeypatch.setenv("DASHSCOPE_API_KEY", "sk-test")
    monkeypatch.setattr(httpx, "post", fake_dashscope('{"ok": 1}', capture))
    out = generator._dashscope_chat([{"role": "user", "content": "识别商品"}],
                                    model=generator.VL_MODEL, image_b64="AAAA")
    assert out == '{"ok": 1}'
    msg = capture["payload"]["messages"][0]
    assert msg["content"][0]["type"] == "image_url"
    assert msg["content"][0]["image_url"]["url"].startswith("data:image/png;base64,AAAA")
    assert capture["headers"]["Authorization"] == "Bearer sk-test"
    assert capture["payload"]["model"] == generator.VL_MODEL


def test_structure_real_path_parses_pim(monkeypatch):
    real = {"product_name": "智能保温杯", "category": "保温杯", "category_en": "Insulated Water Bottle",
            "attributes": {"material": "Stainless Steel"}, "selling_points": ["Keeps cold 24h"],
            "keywords": ["thermos"], "target_audience": "commuters", "use_scenarios": ["office"]}
    monkeypatch.setattr(generator, "MODE", "qwen")
    monkeypatch.setenv("DASHSCOPE_API_KEY", "sk-test")
    monkeypatch.setattr(httpx, "post", fake_dashscope(json.dumps(real, ensure_ascii=False)))
    pim = generator.structure_product("智能保温杯", "保温杯", ["保温24小时"], 9.9, "")
    assert pim["category_en"] == "Insulated Water Bottle"
    assert pim["source"] == "百炼 " + generator.CHAT_MODEL  # 无图入参走文本模型


def test_generate_real_path_parses_listing(monkeypatch):
    real = {"title": "Great Bottle", "bullets": ["A", "B", "C", "D", "E"],
            "description": "desc", "seo_meta": "meta"}
    monkeypatch.setattr(generator, "MODE", "qwen")
    monkeypatch.setenv("DASHSCOPE_API_KEY", "sk-test")
    monkeypatch.setattr(httpx, "post", fake_dashscope(json.dumps(real, ensure_ascii=False)))
    data = generator.generate_listing(generator.structure_product_mock(
        "保温杯", "保温杯", ["保温"], 9.9, ""), "amazon", "en")
    assert data["title"] == "Great Bottle"
    assert data["source"] == "百炼 " + generator.CHAT_MODEL


def test_extract_json_guarantees_dict():
    """模型回包不含 JSON 对象（无花括号）时返回空 dict，避免下游 .update/下标访问崩 AttributeError"""
    assert generator._extract_json("没有 JSON 的一段话") == {}
    assert isinstance(generator._extract_json('{"title": "X"}'), dict)


def test_structure_real_normalizes_malformed_pim(monkeypatch):
    """真实模型 PIM 畸形类型：attributes 数组 / keywords 数字 / 卖点字符串 / 场景 null / 类目英文名数字 → 归一空结构"""
    malformed = {"product_name": "保温杯", "attributes": ["material", "color"], "category_en": 7,
                 "keywords": 123, "selling_points": "not-a-list", "use_scenarios": None}
    monkeypatch.setenv("DASHSCOPE_API_KEY", "sk-test")
    monkeypatch.setattr(httpx, "post", fake_dashscope(json.dumps(malformed, ensure_ascii=False)))
    pim = generator.structure_product_real("保温杯", "保温杯", ["保温"], 9.9, "")
    assert isinstance(pim["attributes"], dict)
    assert pim["keywords"] == []
    assert pim["selling_points"] == []
    assert pim["use_scenarios"] == ["daily use"]
    assert pim["category_en"] == "Product"


def test_generate_real_normalizes_malformed_listing(monkeypatch):
    """真实模型 Listing 畸形类型：title 数字 / bullets 分号字符串 / description 数字 / seo_meta null → 归一后规则校验不崩"""
    malformed = {"title": 12345, "bullets": "First bullet; Second bullet", "description": 999, "seo_meta": None}
    monkeypatch.setenv("DASHSCOPE_API_KEY", "sk-test")
    monkeypatch.setattr(httpx, "post", fake_dashscope(json.dumps(malformed, ensure_ascii=False)))
    data = generator.generate_listing_real({"category_en": "Bottle"}, "amazon", "en")
    assert data["title"] == "12345"
    assert data["bullets"] == ["First bullet", "Second bullet"]
    assert data["description"] == "999"
    assert data["seo_meta"] == ""


def test_structure_degrades_to_mock_on_error(monkeypatch):
    """百炼调用失败 → 自动降级 mock 且 source 标注原因（Demo 永不中断承诺）"""
    monkeypatch.setattr(generator, "MODE", "qwen")

    def boom(*args, **kwargs):
        raise RuntimeError("网络超时")

    monkeypatch.setattr(generator, "structure_product_real", boom)
    pim = generator.structure_product("智能保温杯", "保温杯", ["保温24小时"], 9.9, "")
    assert pim["source"].startswith("mock（百炼调用失败: RuntimeError）")
    assert pim["attributes"]["category"] == "Insulated Water Bottle"  # mock 数据完整


def test_generate_degrades_to_mock_on_error(monkeypatch):
    monkeypatch.setattr(generator, "MODE", "qwen")

    def boom(*args, **kwargs):
        raise RuntimeError("限流")

    monkeypatch.setattr(generator, "generate_listing_real", boom)
    pim = generator.structure_product_mock("保温杯", "保温杯", ["保温"], 9.9, "")
    data = generator.generate_listing(pim, "amazon", "en")
    assert data["source"] == "mock" and data["title"]


def test_real_pim_matches_mock_shape(monkeypatch):
    """真实路径 PIM 与 mock 同形：字段集合与标量/列表类型一致，模型缺键按默认值补齐，不缺键、不返 None"""
    monkeypatch.setenv("DASHSCOPE_API_KEY", "sk-test")
    minimal = {"category_en": "Insulated Water Bottle", "attributes": {"material": "Steel"}}
    monkeypatch.setattr(httpx, "post", fake_dashscope(json.dumps(minimal, ensure_ascii=False)))
    real = generator.structure_product_real("保温杯", "保温杯", ["保温"], 25.99, "欧美")
    mock = generator.structure_product_mock("保温杯", "保温杯", ["保温"], 25.99, "欧美")
    assert set(real) == set(mock)  # 字段集合一致
    for key in ("product_name", "category", "category_en", "target_audience", "source"):
        assert isinstance(real[key], str), (key, type(real[key]))
    assert isinstance(real["attributes"], dict)
    for key in ("selling_points", "keywords", "use_scenarios"):
        assert isinstance(real[key], list) and all(isinstance(x, str) for x in real[key])
    assert isinstance(real["price_usd"], (int, float))


def test_real_listing_matches_mock_shape(monkeypatch):
    """真实路径 Listing 与 mock 同形：标题/描述/SEO/平台/语言/来源为字符串，五点为字符串数组"""
    monkeypatch.setenv("DASHSCOPE_API_KEY", "sk-test")
    listing = {"title": "Great Bottle", "bullets": ["A", "B", "C", "D", "E"],
               "description": "desc", "seo_meta": "meta"}
    monkeypatch.setattr(httpx, "post", fake_dashscope(json.dumps(listing, ensure_ascii=False)))
    real = generator.generate_listing_real({"category_en": "Bottle"}, "amazon", "en")
    mock = generator.generate_listing_mock(
        generator.structure_product_mock("保温杯", "保温杯", ["保温"], 9.9, ""), "amazon", "en")
    assert set(real) == set(mock)
    for key in ("title", "description", "seo_meta", "platform", "language", "source"):
        assert isinstance(real[key], str), (key, type(real[key]))
    assert isinstance(real["bullets"], list) and all(isinstance(x, str) for x in real["bullets"])
