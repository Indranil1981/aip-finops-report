import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
T = json.loads((ROOT / "logicapp" / "workflow.template.json").read_text())
WF = next(r for r in T["resources"] if r["type"] == "Microsoft.Logic/workflows")
D = WF["properties"]["definition"]


def walk_actions(actions, scope="root"):
    """Yields (scope, name, action) for every action, including nested ones (If, Switch)."""
    for name, a in actions.items():
        yield scope, name, a
        for key in ("actions",):
            if key in a:
                yield from walk_actions(a[key], name)
        if "else" in a:
            yield from walk_actions(a["else"].get("actions", {}), name + "/else")
        for case in a.get("cases", {}).values():
            yield from walk_actions(case.get("actions", {}), name + "/case")
        if "default" in a:
            yield from walk_actions(a["default"].get("actions", {}), name + "/default")


def strings(o):
    if isinstance(o, str):
        yield o
    elif isinstance(o, dict):
        for k, v in o.items():
            yield k
            yield from strings(v)
    elif isinstance(o, list):
        for v in o:
            yield from strings(v)


class Template(unittest.TestCase):
    def test_workflow_parameters_used_are_declared(self):
        used = set()
        for s in strings(D["actions"]):
            if "@" in s:
                used |= set(re.findall(r"parameters\('([^']+)'\)", s))
        self.assertTrue(used <= set(D["parameters"]), used - set(D["parameters"]))

    def test_arm_parameters_used_are_declared_and_passed(self):
        used = set()
        for s in strings(T["resources"]) :
            if s.startswith("["):
                used |= set(re.findall(r"parameters\('([^']+)'\)", s))
        self.assertTrue(used <= set(T["parameters"]), used - set(T["parameters"]))
        passed = set(WF["properties"]["parameters"])
        self.assertEqual(passed, set(D["parameters"]))     # every workflow parameter gets a value

    def test_run_after_targets_exist_in_their_scope(self):
        scopes = {}
        for scope, name, _ in walk_actions(D["actions"]):
            scopes.setdefault(scope, set()).add(name)
        for scope, name, a in walk_actions(D["actions"]):
            for target in a.get("runAfter", {}):
                self.assertIn(target, scopes[scope], f"{name} runs after unknown {target}")

    def test_sensitive_steps_hide_data_in_run_history(self):
        acts = {name: a for _, name, a in walk_actions(D["actions"])}
        for name in ("Build_report", "Send_with_Outlook", "Send_with_Graph"):
            self.assertEqual(acts[name]["runtimeConfiguration"]["secureData"]["properties"], ["inputs", "outputs"])

    def test_recipients_are_filtered_by_domain_before_sending(self):
        acts = {name: a for _, name, a in walk_actions(D["actions"])}
        self.assertIn("endsWith(toLower(item())", acts["Filter_recipients"]["inputs"]["where"])
        self.assertIn("body('Filter_recipients')", acts["Send_with_Outlook"]["inputs"]["body"]["To"])
        self.assertEqual(acts["Graph_recipients"]["inputs"]["from"], "@body('Filter_recipients')")

    def test_graph_send_uses_managed_identity_and_escaped_odata_type(self):
        acts = {name: a for _, name, a in walk_actions(D["actions"])}
        g = acts["Send_with_Graph"]["inputs"]
        self.assertEqual(g["authentication"], {"type": "ManagedServiceIdentity", "audience": "https://graph.microsoft.com"})
        self.assertIn("@@odata.type", g["body"]["message"]["attachments"][0])

    def test_send_modes_and_failed_run_alert(self):
        sw = D["actions"]["Send_report"]
        self.assertEqual({c["case"] for c in sw["cases"].values()}, {"outlook", "graph"})
        self.assertEqual(T["parameters"]["sendMode"]["allowedValues"], ["outlook", "graph"])
        alert = next(r for r in T["resources"] if r["type"] == "Microsoft.Insights/metricAlerts")
        self.assertEqual(alert["properties"]["criteria"]["allOf"][0]["metricName"], "RunsFailed")

    def test_example_parameter_files_cover_required_parameters(self):
        required = {k for k, v in T["parameters"].items() if "defaultValue" not in v} - {"functionKey"}
        for f in ("parameters.monthly-dev.example.json", "parameters.weekly-mtd-dev.example.json"):
            p = json.loads((ROOT / "logicapp" / f).read_text())["parameters"]
            self.assertTrue(required <= set(p), (f, required - set(p)))
            self.assertNotIn("functionKey", p)        # the key is passed at deploy time, never stored in a file


if __name__ == "__main__":
    unittest.main()
