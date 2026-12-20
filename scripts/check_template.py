"""Static structural checker for template.yaml (does not replace sam validate)."""

import pathlib
import sys
import yaml


class CFNLoader(yaml.SafeLoader):
    pass


def _cfn_tag(loader, tag_suffix, node):
    if isinstance(node, yaml.ScalarNode):
        return {f"!{tag_suffix}": loader.construct_scalar(node)}
    if isinstance(node, yaml.SequenceNode):
        return {f"!{tag_suffix}": loader.construct_sequence(node)}
    return {f"!{tag_suffix}": loader.construct_mapping(node)}


CFNLoader.add_multi_constructor("!", _cfn_tag)


def main():
    path = pathlib.Path(__file__).resolve().parent.parent / "template.yaml"
    doc = yaml.load(path.read_text(encoding="utf-8"), Loader=CFNLoader)
    assert isinstance(doc, dict), "template.yaml must parse to a mapping"

    params = doc.get("Parameters", {})
    assert params["EnableAlerts"]["Default"] == "false", "EnableAlerts must default to false"
    assert params["AlertEmail"]["Default"].endswith(".invalid"), "AlertEmail default must be .invalid"
    assert params["AllowedOrigin"]["Default"] != "*", "AllowedOrigin must not default to wildcard *"

    conds = doc.get("Conditions", {})
    assert "AlertsEnabled" in conds, "Missing AlertsEnabled condition"

    globals_fn = doc.get("Globals", {}).get("Function", {})
    assert globals_fn.get("Tracing") == "Active", "Expected X-Ray Active tracing"

    resources = doc.get("Resources", {})
    for name in ("Trips", "Pings", "Topic", "AlertSubscription", "Api", "Fn", "FnErrorsAlarm"):
        assert name in resources, f"Missing required resource {name}"

    # Verify stack-scoped resource names (no hardcoded global-per-region collisions).
    for res_name, prop in (("Trips", "TableName"), ("Pings", "TableName"), ("Topic", "TopicName")):
        val = resources[res_name]["Properties"].get(prop)
        assert isinstance(val, dict) and "!Sub" in val and "${AWS::StackName}" in val["!Sub"], (
            f"{res_name}.{prop} should use !Sub with ${{AWS::StackName}}"
        )

    assert resources["AlertSubscription"].get("Condition") == "AlertsEnabled"
    assert resources["Trips"]["Properties"]["TimeToLiveSpecification"]["Enabled"] is True
    assert resources["Pings"]["Properties"]["TimeToLiveSpecification"]["Enabled"] is True

    api_props = resources["Api"]["Properties"]
    assert "DefinitionBody" in api_props, "Inline DefinitionBody required for SAM HttpApi CORS"
    assert "CorsConfiguration" in api_props, "Missing CorsConfiguration"

    fn_props = resources["Fn"]["Properties"]
    tick = fn_props["Events"]["Tick"]
    assert tick["Type"] == "ScheduleV2", "Expected EventBridge Scheduler (ScheduleV2)"
    assert tick["Properties"]["DeadLetterConfig"]["Type"] == "SQS", "Expected SQS DLQ on ScheduleV2"
    assert fn_props["Environment"]["Variables"]["ENABLE_ALERTS"] == {"!Ref": "EnableAlerts"}

    print("template.yaml structural checks PASSED")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"template.yaml check FAILED: {exc}", file=sys.stderr)
        sys.exit(1)
