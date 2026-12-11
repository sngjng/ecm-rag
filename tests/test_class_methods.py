from service.class_methods import format_class_methods, requested_class, requested_method


def test_method_list_matches_class_names_and_not_method_behavior():
    assert requested_class("OrderService 클래스의 메소드 리스트 알려줘") == "OrderService"
    assert requested_class("com.example.OrderService의 메서드 목록 알려줘") == "com.example.OrderService"
    assert requested_class("List methods in class com.example.OrderService") == "com.example.OrderService"
    assert requested_class("OrderService와 JobService 메서드 목록") is None
    assert requested_class("OrderService.load에서 오류 원인은?") is None


def test_named_method_matches_followup_and_qualified_reference():
    assert requested_method("sendSoapInternalTrace 메서드는?") == ("", "", "sendSoapInternalTrace")
    assert requested_method("ExternalAdapter 클래스의 `sendSoapInternalTrace` 메서드를 알려주세요.") == (
        "", "ExternalAdapter", "sendSoapInternalTrace",
    )
    assert requested_method("`jef.application.resource.external.ExternalAdapter.sendSoapInternalTrace()` 설명해 줘") == (
        "jef.application.resource.external", "ExternalAdapter", "sendSoapInternalTrace",
    )
    assert requested_method("ExternalAdapter 클래스의 메서드 목록") is None
    assert requested_method("sendInternalTrace 메서드와 sendSoapInternalTrace 메서드의 차이는?") is None


def test_method_inventory_keeps_overloads_and_separates_sources():
    common = {
        "asset_id": "a", "asset_type": "source_code", "parser_type": "source_code",
        "version_label": "1", "title": "운영 소스", "source_filename": "service.jar",
        "file_path": "OrderService.java", "language": "java", "kind": "decompiled_code_symbol",
        "symbol_type": "method", "symbol_name": "load",
    }
    rows = [
        dict(common, version_id="v1", package_name="order", start_line=12, end_line=14, signature="load(int flags)"),
        dict(common, version_id="v1", package_name="order", start_line=17, end_line=30, signature="load(String name)"),
        dict(common, version_id="v2", package_name="test", start_line=6, end_line=7, signature="load()"),
    ]
    answer, results = format_class_methods("OrderService", rows)
    assert "order.OrderService · 2개 [1]" in answer
    assert "test.OrderService · 1개 [2]" in answer
    assert "load(int flags)" in answer
    assert "load(String name)" in answer
    assert "17–30행" in answer
    assert [row["version_id"] for row in results] == ["v1", "v2"]
