"""Checks the Azure DevOps pipeline files (devops/pipelines), which follow the AI Platform's pipeline structure."""

import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

try:
    import yaml
except (
    ImportError
):  # PyYAML is in the test group (pyproject.toml); without it, these checks are skipped
    yaml = None

ROOT = Path(__file__).resolve().parents[1]
PIPES = ROOT / "devops" / "pipelines"


@unittest.skipUnless(yaml, "PyYAML not installed")
class PipelineFiles(unittest.TestCase):
    def load(self, path):
        return yaml.safe_load(path.read_text())

    def test_structure_matches_the_platform_layout(self):
        for rel in (
            "finops/finops-config.yml",
            "finops/deploy-finops-dev.yml",
            "finops/test-finops.yml",
            "finops/cve-scan-finops.yml",
            "templates/static-analysis-template.yml",
            "templates/test-template.yml",
            "templates/build-template.yml",
            "templates/deployment-template.yml",
            "templates/security-scan-template.yml",
            "scripts/check-deployment.sh",
            "scripts/export-requirements.sh",
            "scripts/security-gating.ps1",
        ):
            self.assertTrue((PIPES / rel).is_file(), rel)
        for rel in (
            "pyproject.toml",
            ".coveragerc",
            ".pre-commit-config.yaml",
            "tests/conftest.py",
        ):
            self.assertTrue((ROOT / rel).is_file(), rel)
        self.assertFalse(
            (ROOT / "azure-pipelines.yml").exists(),
            "the old root pipeline file should be gone",
        )
        for old in (
            "deploy-finops-qa.yml",
            "deploy-finops-prod.yml",
        ):  # one pipeline releases to every environment
            self.assertFalse((PIPES / "finops" / old).exists(), old)

    def test_every_template_reference_resolves_and_gets_its_parameters(self):
        switch_sets = [{}]  # as shipped in finops-config.yml
        if three_releases_supported():
            switch_sets.append(ALL_ON)
        for pipeline in (PIPES / "finops").glob("*.yml"):
            doc = self.load(pipeline)
            if "stages" not in doc:
                continue
            for switches in switch_sets:
                for call in template_calls(pipeline, switches):
                    target = (pipeline.parent / call["template"]).resolve()
                    self.assertTrue(
                        target.is_file(), f"{pipeline.name} -> {call['template']}"
                    )
                    params = self.load(target)["parameters"]
                    declared = {p["name"] for p in params}
                    required = {p["name"] for p in params if "default" not in p}
                    given = set(call.get("parameters", {}))
                    self.assertTrue(
                        required <= given <= declared,
                        f"{pipeline.name} -> {target.name}: {given}",
                    )
            config_refs = [
                v["template"]
                for v in doc["variables"]
                if isinstance(v, dict) and "template" in v
            ]
            self.assertEqual(config_refs, ["finops-config.yml"], pipeline.name)

    def test_config_defines_every_variable_the_pipelines_use(self):
        config = self.load(PIPES / "finops" / "finops-config.yml")["variables"]
        for pipeline in (PIPES / "finops").glob("*.yml"):
            text = pipeline.read_text()
            used = set(re.findall(r"\$\(([A-Z][A-Z0-9_]+)\)", text)) | set(
                re.findall(r"variables\.([A-Z][A-Z0-9_]+)", text)
            )
            self.assertTrue(
                used <= set(config),
                f"{pipeline.name} uses undefined: {sorted(used - set(config))}",
            )
        self.assertEqual(config["DEV_ACA_POOL"], "POOL-AIP-DEV")
        self.assertEqual(config["PYTHON_VERSION"], "3.11")

    def test_pools_tests_on_microsoft_hosted_build_and_release_self_hosted(self):
        test = (PIPES / "templates" / "test-template.yml").read_text()
        self.assertIn("vmImage: ubuntu-latest", test)  # tests need no private access
        self.assertNotIn("DownloadSecureFile@1", test)  # so no Zscaler step there
        for name in ("build-template.yml", "deployment-template.yml"):
            text = (PIPES / "templates" / name).read_text()
            self.assertIn("name: ${{ parameters.ACA_POOL }}", text, name)
            self.assertNotIn("vmImage", text, name)
            self.assertNotIn(
                "DownloadSecureFile", text, name
            )  # the pool's machines already trust the proxy

    def test_build_targets_the_function_apps_python_whatever_the_agent_has(self):
        build = (PIPES / "templates" / "build-template.yml").read_text()
        self.assertIn('--target=".python_packages/lib/site-packages"', build)
        for flag in (
            "--python-version ${{ parameters.PYTHON_VERSION }}",
            "--implementation cp",
            "--platform manylinux2014_x86_64",
            "--only-binary=:all:",
            "-r requirements.txt",
        ):
            self.assertIn(
                flag, build
            )  # packages for the Function App's Python, not the agent's
        self.assertNotIn(
            "UsePythonVersion", build
        )  # the pool can't provide other Python versions
        self.assertNotIn("--no-binary", build)  # every package is available ready-built
        release = (PIPES / "templates" / "deployment-template.yml").read_text()
        self.assertIn(
            "func azure functionapp publish ${{ parameters.FUNCTION_APP_NAME }} --python --no-build",
            release,
        )
        self.assertIn(
            "az functionapp deployment source config-zip", release
        )  # fallback without Core Tools
        self.assertIn("scripts/check-deployment.sh", release)

    def test_release_triggers_on_main_for_any_code_change(self):
        trig = self.load(PIPES / "finops" / "deploy-finops-dev.yml")["trigger"]
        self.assertEqual(trig["branches"]["include"], ["main"])
        paths = trig["paths"]["include"]
        for folder in ("api", "tests", "tools", "devops"):
            self.assertIn(folder, paths)  # a plain folder covers its sub-folders
        self.assertFalse(
            any("*" in p for p in paths), paths
        )  # "api/*" would miss api/chargeback/...
        for file in ("pyproject.toml", "uv.lock"):
            self.assertIn(file, paths)  # dependency changes are released too
        self.assertEqual(
            self.load(PIPES / "finops" / "test-finops.yml")["trigger"], "none"
        )  # PRs: branch policy

    def test_static_analysis_then_tests_with_coverage_on_every_run(self):
        test = (PIPES / "templates" / "test-template.yml").read_text()
        self.assertIn("uv run --no-sync pytest", test)
        self.assertIn("--cov-fail-under=${{ parameters.COVERAGE_MINIMUM }}", test)
        self.assertIn("PublishTestResults@2", test)
        self.assertIn("PublishCodeCoverageResults@2", test)
        self.assertNotIn(
            "ruff", test
        )  # the code checks moved to the Static Analysis stage
        for pipeline in ("test-finops.yml", "deploy-finops-dev.yml"):
            path = PIPES / "finops" / pipeline
            stages = [s["template"] for s in template_calls(path)]
            self.assertEqual(
                stages[:2],
                [
                    "../templates/static-analysis-template.yml",
                    "../templates/test-template.yml",
                ],
                pipeline,
            )  # they gate every run
            expanded = {s["stage"]: s for s in expand_stages(path)}
            self.assertNotIn("dependsOn", expanded["StaticAnalysis"])  # it runs first
            self.assertEqual(
                expanded["Test"]["dependsOn"], "StaticAnalysis", pipeline
            )  # tests only if it passes

    def test_static_analysis_runs_the_pre_commit_hooks(self):
        doc = self.load(PIPES / "templates" / "static-analysis-template.yml")
        stage = doc["stages"][0]
        self.assertEqual(
            (stage["stage"], stage["displayName"]),
            ("StaticAnalysis", "Static Analysis"),
        )
        job = stage["jobs"][0]
        self.assertEqual(
            job["pool"], {"vmImage": "ubuntu-latest"}
        )  # no private access needed
        scripts = [s["script"] for s in job["steps"] if "script" in s]
        self.assertIn(
            "uv sync --locked --only-group dev", scripts
        )  # pre-commit and ruff from uv.lock
        self.assertIn(
            "uv run --no-sync pre-commit run --all-files --show-diff-on-failure",
            scripts,
        )
        self.assertEqual(
            {p["name"] for p in doc["parameters"]} - {"UV_VERSION"}, {"PYTHON_VERSION"}
        )

    def test_the_hooks_check_every_file_with_the_locked_ruff(self):
        config = self.load(ROOT / ".pre-commit-config.yaml")
        hooks = {h["id"]: (r["repo"], h) for r in config["repos"] for h in r["hooks"]}
        for standard in (
            "check-yaml",
            "check-json",
            "end-of-file-fixer",
            "trailing-whitespace",
            "check-merge-conflict",
        ):
            self.assertEqual(
                hooks[standard][0],
                "https://github.com/pre-commit/pre-commit-hooks",
                standard,
            )
        remote = [r for r in config["repos"] if r["repo"] != "local"]
        self.assertTrue(
            all(re.fullmatch(r"v\d+\.\d+\.\d+", r["rev"]) for r in remote)
        )  # pinned revisions
        self.assertFalse(
            any("ruff" in r["repo"] for r in remote)
        )  # no second ruff beside the locked one
        for hook_id, command in (
            ("ruff", "ruff check"),
            ("ruff-format", "ruff format"),
        ):
            repo, hook = hooks[hook_id]
            self.assertEqual((repo, hook["language"]), ("local", "system"), hook_id)
            self.assertTrue(
                hook["entry"].startswith(f"uv run --no-sync {command} "), hook_id
            )
            self.assertIn(
                "--force-exclude", hook["entry"]
            )  # pyproject.toml's exclusions still apply
        self.assertRegex(
            "api/certs/zscaler-certificate.pem", config["exclude"]
        )  # the hooks never change it
        self.assertNotRegex("api/certs/README.md", config["exclude"])

    def test_pull_requests_run_the_static_analysis_and_the_tests_only(self):
        """The pull request check (branch policy build validation) and the weekly CVE scan are separate pipelines."""
        pr = self.load(PIPES / "finops" / "test-finops.yml")
        self.assertEqual(
            [s["template"] for s in pr["stages"]],
            [
                "../templates/static-analysis-template.yml",
                "../templates/test-template.yml",
            ],
        )
        self.assertNotIn("schedules", pr)  # no weekly run here
        self.assertEqual(pr["trigger"], "none")  # pull requests: the branch policy

    def test_a_weekly_scan_of_main_looks_for_new_cve_findings_only(self):
        scan = self.load(PIPES / "finops" / "cve-scan-finops.yml")
        self.assertEqual(
            [s["template"] for s in scan["stages"]],
            ["../templates/security-scan-template.yml"],
        )
        [schedule] = scan["schedules"]
        self.assertEqual(
            (schedule["cron"], schedule["branches"]["include"], schedule["always"]),
            ("0 0 * * 0", ["main"], True),
        )  # weekly, even when nothing changed
        self.assertEqual(
            (scan["trigger"], scan["pr"]), ("none", "none")
        )  # never on a push or a pull request
        sec = (PIPES / "templates" / "security-scan-template.yml").read_text()
        for task in (
            "AdvancedSecurity-Codeql-Init@1",
            "AdvancedSecurity-Dependency-Scanning@1",
            "AdvancedSecurity-Codeql-Analyze@1",
            "devops/pipelines/scripts/security-gating.ps1",
            "https://app.vssps.visualstudio.com/.default",
        ):
            self.assertIn(task, sec)
        gating = [
            s
            for s in self.load(PIPES / "templates" / "security-scan-template.yml")[
                "stages"
            ]
            if s["stage"] == "SecurityGating"
        ][0]
        self.assertEqual(gating["dependsOn"], "SecurityScan")

    def test_dependency_cves_block_at_high_and_critical(self):
        policy = (PIPES / "scripts" / "security-gating.ps1").read_text()
        self.assertRegex(policy, r'"dependency"\s*=\s*@\("critical", "high"\)')
        self.assertRegex(
            policy, r'"code"\s*=\s*@\("critical", "high", "medium", "error"\)'
        )

    def test_packages_come_only_from_the_lock_or_the_requirements_file(self):
        """No package is installed by name, except uv itself: the tests install from uv.lock, the build from the
        requirements file exported from it."""
        self.assertFalse(
            (ROOT / "devops" / "requirements-dev.txt").exists()
        )  # replaced by pyproject.toml groups
        takes_value = {
            "--target",
            "-t",
            "--platform",
            "--python-version",
            "--implementation",
            "--abi",
            "--no-binary",
            "--only-binary",
            "-r",
            "--requirement",
            "-c",
            "--constraint",
        }
        checked = 0
        for path in PIPES.rglob("*.yml"):
            text = path.read_text().replace("\\\n", " ")  # join continued lines
            for line in text.splitlines():
                if "pip install" not in line or line.strip().startswith("#"):
                    continue
                words = (
                    re.sub(r"\$\{\{.*?\}\}", "EXPR", line)
                    .split("pip install", 1)[1]
                    .split()
                )  # ${{ }} is one value
                packages, skip = [], False
                for w in words:
                    if skip:
                        skip = False
                    elif w in takes_value:
                        skip = True
                    elif not w.startswith("-"):
                        packages.append(w.strip('"'))
                if packages == ["pip"] and "--upgrade" in words:
                    continue
                checked += 1
                self.assertTrue(
                    packages == []
                    or (len(packages) == 1 and packages[0].startswith("uv==")),
                    f"{path.name}: packages named inline: {line.strip()}",
                )
        self.assertGreaterEqual(
            checked, 3
        )  # uv for static analysis and tests, the build install
        test = (PIPES / "templates" / "test-template.yml").read_text()
        self.assertIn("uv sync --locked --group test", test)
        self.assertIn(
            "bash devops/pipelines/scripts/export-requirements.sh --check", test
        )
        static = (PIPES / "templates" / "static-analysis-template.yml").read_text()
        self.assertIn("uv sync --locked --only-group dev", static)

    def test_no_xlsxwriter_and_a_plain_build_install(self):
        req = (ROOT / "api" / "requirements.txt").read_text()
        self.assertNotRegex(req, r"(?m)^xlsxwriter")  # the proxy refuses its wheel file
        self.assertRegex(req, r"(?m)^openpyxl==")
        build = (PIPES / "templates" / "build-template.yml").read_text()
        self.assertNotIn("--no-binary", build)  # no source builds needed any more


@unittest.skipUnless(
    shutil.which("bash") and os.name != "nt",
    "needs bash on Linux or macOS; the pipeline runs these on Linux (on Windows, bash can't see the "
    "stand-in commands put on the PATH)",
)
class HealthCheckScript(unittest.TestCase):
    """Runs check-deployment.sh with stand-in az and curl commands."""

    def run_script(
        self,
        curl_succeeds_on,
        show_says="func-test.azurewebsites.net",
        resource_says="",
    ):
        """show_says / resource_says: what the stand-in returns for az functionapp show / az resource show."""
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "az").write_text(
                "#!/usr/bin/env bash\n"
                f'if [ "$1" = functionapp ]; then echo "{show_says}"; else echo "{resource_says}"; fi\n'
            )
            Path(tmp, "curl").write_text(
                "#!/usr/bin/env bash\n"
                f"n=$(( $(cat {tmp}/count 2>/dev/null || echo 0) + 1 )); echo $n > {tmp}/count\n"
                f'echo "$@" >> {tmp}/calls\n'
                f'if [ $n -ge {curl_succeeds_on} ]; then echo \'{{"status":"ok"}}\'; exit 0; fi; exit 22\n'
            )
            Path(tmp, "sleep").write_text("#!/usr/bin/env bash\nexit 0\n")
            for f in ("az", "curl", "sleep"):
                os.chmod(Path(tmp, f), 0o755)
            bundle = Path(tmp, "ca.pem")
            bundle.write_text("cert")
            env = dict(os.environ, PATH=f"{tmp}:{os.environ['PATH']}")
            r = subprocess.run(
                [
                    "bash",
                    str(PIPES / "scripts" / "check-deployment.sh"),
                    "rg",
                    "app",
                    str(bundle),
                ],
                capture_output=True,
                text=True,
                env=env,
            )
            return r, Path(tmp, "calls").read_text()

    def test_succeeds_when_the_app_answers(self):
        r, calls = self.run_script(curl_succeeds_on=1)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("https://func-test.azurewebsites.net/api/health", calls)
        self.assertIn("--cacert", calls)

    def test_retries_then_succeeds(self):
        r, _ = self.run_script(curl_succeeds_on=3)
        self.assertEqual(r.returncode, 0)
        self.assertIn("attempt 3", r.stdout)

    def test_empty_address_from_functionapp_show_falls_back_to_the_resource_api(self):
        r, calls = self.run_script(
            curl_succeeds_on=1, show_says="", resource_says="func-res.azurewebsites.net"
        )
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn(
            "https://func-res.azurewebsites.net/api/health", calls
        )  # not https:///api/health

    def test_no_address_anywhere_uses_the_standard_one(self):
        for empty in ("", "None"):
            r, calls = self.run_script(
                curl_succeeds_on=1, show_says=empty, resource_says=empty
            )
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn(
                "https://app.azurewebsites.net/api/health", calls
            )  # "app" is the name passed
            self.assertIn("using the standard address", r.stdout)

    def test_fails_after_six_attempts_with_a_clear_error(self):
        r, calls = self.run_script(curl_succeeds_on=99)
        self.assertEqual(r.returncode, 1)
        self.assertEqual(calls.count("/api/health"), 6)
        self.assertIn("did not answer its health check", r.stdout)


ALL_ON = {
    "SECURITY_GATE_ENABLED": "true",
    "QA_RELEASE_ENABLED": "true",
    "PROD_RELEASE_ENABLED": "true",
}
_EXPR = re.compile(r"\$\{\{\s*(.*?)\s*\}\}")


def config_variables(switches=None):
    """finops-config.yml's variables, with the given switches set (for example QA_RELEASE_ENABLED='true')."""
    values = dict(
        yaml.safe_load((PIPES / "finops" / "finops-config.yml").read_text())[
            "variables"
        ]
    )
    values.update(switches or {})
    return values


def _value(expr, context):
    """The value of parameters.X or variables.X; other expressions are conditions."""
    kind, _, name = expr.partition(".")
    if kind in ("parameters", "variables") and name.isidentifier():
        return context[kind].get(
            name, ""
        )  # Azure DevOps: an unknown template variable is empty
    return evaluate(expr, "", {**context["variables"], **context["parameters"]}, True)


def resolve(node, context):
    """Applies the template expressions the pipelines use, as Azure DevOps does when it compiles a run:
    ${{ parameters.X }} and ${{ variables.X }} values, and ${{ if }} / ${{ elseif }} / ${{ else }} insertion in lists
    and mappings."""
    if isinstance(node, str):
        whole = _EXPR.fullmatch(node.strip())
        if whole and not whole.group(1).startswith(("if ", "elseif ", "else")):
            return _value(whole.group(1), context)
        return _EXPR.sub(lambda m: str(_value(m.group(1), context)), node)
    if isinstance(node, list):
        out, taken = [], None
        for item in node:
            key = (
                next(iter(item)) if isinstance(item, dict) and len(item) == 1 else None
            )
            chosen, taken = _branch(key, taken, context)
            if chosen is None:
                out.append(resolve(item, context))
            elif chosen:
                out += resolve(item[key], context)
        return out
    if isinstance(node, dict):
        out, taken = {}, None
        for key, value in node.items():
            chosen, taken = _branch(key, taken, context)
            if chosen is None:
                out[resolve(key, context)] = resolve(value, context)
            elif chosen:
                out.update(resolve(value, context))
        return out
    return node


def _branch(key, taken, context):
    """For a conditional key: (True or False: insert it or not, whether its chain was taken). Otherwise (None, None)."""
    m = _EXPR.fullmatch(key.strip()) if isinstance(key, str) else None
    word = m.group(1).split(" ", 1)[0] if m else ""
    if word == "if":
        hit = bool(_value(m.group(1)[3:], context))
        return hit, hit
    if word == "elseif":
        hit = not taken and bool(_value(m.group(1)[7:], context))
        return hit, taken or hit
    if word == "else":
        return not taken, True
    return None, None


def run_parameters(doc, given=None):
    """The pipeline's runtime parameters (chosen when it's run by hand): their defaults, or the values given, rendered
    as Azure DevOps puts them into the YAML (a boolean as True or False)."""
    values = {p["name"]: p.get("default") for p in doc.get("parameters") or []}
    values.update(given or {})
    return {k: (str(v) if isinstance(v, bool) else v) for k, v in values.items()}


def template_calls(pipeline_path, switches=None, run=None):
    """The pipeline's stage template calls, with its ${{ if }} blocks applied for these switches and run parameters."""
    doc = yaml.safe_load(pipeline_path.read_text())
    return resolve(
        doc["stages"],
        {
            "variables": config_variables(switches),
            "parameters": run_parameters(doc, run),
        },
    )


def expand_stages(pipeline_path, switches=None, run=None):
    """The pipeline's stages as Azure DevOps compiles them: each template expanded with the values passed (or its
    defaults), for finops-config.yml's switches as shipped or as given, and the run parameters chosen."""
    variables = config_variables(switches)
    stages = []
    for call in template_calls(pipeline_path, switches, run):
        template = yaml.safe_load(
            (pipeline_path.parent / call["template"]).resolve().read_text()
        )
        params = {
            p["name"]: p["default"] for p in template["parameters"] if "default" in p
        }
        params.update(call.get("parameters", {}))
        stages += resolve(
            template["stages"], {"variables": variables, "parameters": params}
        )
    return stages


def steps_of(stage):
    """Every step of a stage: plain jobs' steps and deployment jobs' deploy steps."""
    steps = []
    for job in stage["jobs"]:
        steps += job.get("steps", []) + job.get("strategy", {}).get("runOnce", {}).get(
            "deploy", {}
        ).get("steps", [])
    return steps


def three_releases_supported():
    """Whether deployment-template.yml takes a stage name (and so can be used for DEV, QA and PROD in one pipeline).
    The virtual desktop's branch keeps its own copy of that file, which gets these parameters before QA is switched
    on (docs/pipeline.md); until then the tests that need QA and PROD skip there."""
    template = yaml.safe_load(
        (PIPES / "templates" / "deployment-template.yml").read_text()
    )
    return {"STAGE_NAME", "DEPENDS_ON"} <= {p["name"] for p in template["parameters"]}


def evaluate(expr, branch, variables, dependencies_succeeded):
    """Evaluates the expressions used here: and(), or(), in(), eq(), succeeded(), variables['X'] and variables.X."""
    expr = expr.strip()
    if expr == "succeeded()":
        return dependencies_succeeded
    if expr.startswith("variables["):
        key = expr[len("variables['") : -2]
        return branch if key == "Build.SourceBranch" else variables.get(key, "")
    if expr.startswith(("variables.", "parameters.")):
        return variables.get(expr.split(".", 1)[1], "")
    if expr.startswith("'"):
        return expr.strip("'")
    name, inner = expr.split("(", 1)
    args, depth, cur = [], 0, ""
    for ch in inner[:-1]:
        if ch == "," and depth == 0:
            args.append(cur)
            cur = ""
            continue
        depth += ch == "(" or ch == "["
        depth -= ch == ")" or ch == "]"
        cur += ch
    args.append(cur)
    vals = [evaluate(a, branch, variables, dependencies_succeeded) for a in args]
    if name == "and":
        return all(vals)
    if name == "or":
        return any(vals)
    if name == "eq":
        return str(vals[0]).lower() == str(vals[1]).lower()
    if name == "in":
        return str(vals[0]).lower() in [str(v).lower() for v in vals[1:]]
    raise ValueError(name)


@unittest.skipUnless(yaml, "PyYAML not installed")
class ReleasePipeline(unittest.TestCase):
    """One pipeline, as Microsoft documents multistage pipelines: on each merge into main, static analysis and tests,
    one build, then that same package to DEV, then QA, then PROD, each after its environment's approval. QA, PROD and
    the security gate are in the pipeline only once switched on in finops-config.yml."""

    PATH = PIPES / "finops" / "deploy-finops-dev.yml"
    RELEASES = {"DEV": "Release", "QA": "Release_QA", "PROD": "Release_PROD"}

    def stages(self, run=None, **switches):
        return {s["stage"]: s for s in expand_stages(self.PATH, switches, run)}

    def need_three_releases(self):
        if not three_releases_supported():
            self.skipTest(
                "deployment-template.yml has no STAGE_NAME parameter yet (the branch's copy): "
                "add it before switching QA on (docs/pipeline.md)"
            )

    def test_one_pipeline_on_merge_into_main_everything_switched_off_as_shipped(self):
        doc = yaml.safe_load(self.PATH.read_text())
        self.assertEqual(doc["trigger"]["branches"]["include"], ["main"])
        config = config_variables()
        for switch in ALL_ON:
            self.assertEqual(
                config[switch], "false", switch
            )  # switched on later, through a pull request
        self.assertEqual(
            list(self.stages()), ["StaticAnalysis", "Test", "Build", "Release"]
        )
        self.assertEqual(
            self.stages()["Release"]["jobs"][0]["environment"],
            "$(DEV_DEPLOYMENT_ENVIRONMENT)",
        )

    def test_dev_works_with_any_copy_of_the_template(self):
        dev = [
            c
            for c in template_calls(self.PATH)
            if c["template"].endswith("deployment-template.yml")
        ]
        self.assertEqual(len(dev), 1)
        self.assertFalse(
            {"STAGE_NAME", "DEPENDS_ON"} & set(dev[0]["parameters"])
        )  # the defaults: Release, Build

    def test_everything_switched_on(self):
        self.need_three_releases()
        stages = self.stages(**ALL_ON)
        self.assertEqual(
            list(stages),
            [
                "StaticAnalysis",
                "Test",
                "SecurityScan",
                "SecurityGating",
                "Build",
                "Release",
                "Release_QA",
                "Release_PROD",
            ],
        )
        self.assertEqual(
            stages["Build"]["dependsOn"], ["Test", "SecurityGating"]
        )  # no package before the gate
        self.assertEqual(
            [stages[s]["dependsOn"] for s in ("Release", "Release_QA", "Release_PROD")],
            ["Build", "Release", "Release_QA"],
        )  # DEV, then QA, then PROD

    def test_each_switch_on_its_own(self):
        gate = self.stages(SECURITY_GATE_ENABLED="true")
        self.assertEqual(
            list(gate),
            [
                "StaticAnalysis",
                "Test",
                "SecurityScan",
                "SecurityGating",
                "Build",
                "Release",
            ],
        )
        self.assertEqual(gate["Build"]["dependsOn"], ["Test", "SecurityGating"])
        self.assertEqual(self.stages()["Build"]["dependsOn"], "Test")
        self.assertEqual(
            list(self.stages(PROD_RELEASE_ENABLED="true")),
            ["StaticAnalysis", "Test", "Build", "Release"],
        )
        self.need_three_releases()
        self.assertEqual(
            list(self.stages(QA_RELEASE_ENABLED="true"))[-2:], ["Release", "Release_QA"]
        )

    def test_the_same_package_goes_to_every_environment(self):
        self.need_three_releases()
        stages = self.stages(**ALL_ON)
        publishers = [
            name
            for name, s in stages.items()
            if any(
                "publish" in step and step.get("artifact") == "drop"
                for step in steps_of(s)
            )
        ]
        self.assertEqual(publishers, ["Build"])  # built once
        for env, name in self.RELEASES.items():
            steps = steps_of(stages[name])
            self.assertIn(
                {"download": "current", "artifact": "drop"}, steps, env
            )  # this run's package
            text = json.dumps(steps)
            self.assertIn("$(Pipeline.Workspace)/drop/func-package.zip", text, env)
            self.assertNotIn("pip install", text, env)  # nothing rebuilt on the way

    def test_each_release_uses_its_own_environment(self):
        self.need_three_releases()
        stages = self.stages(**ALL_ON)
        for env, name in self.RELEASES.items():
            release = stages[name]
            self.assertEqual(release["displayName"], f"Release to {env}")
            job = release["jobs"][0]
            self.assertEqual(
                job["environment"], f"$({env}_DEPLOYMENT_ENVIRONMENT)"
            )  # its own approvals
            self.assertEqual(job["pool"]["name"], f"$({env}_ACA_POOL)")
            text = yaml.safe_dump(job)
            for key in (
                "ADO_SERVICE_CONNECTION",
                "RESOURCE_GROUP",
                "FUNCTION_APP_NAME",
            ):
                self.assertIn(f"$({env}_{key})", text, f"{env} {key}")
            other = {"DEV", "QA", "PROD"} - {env}
            self.assertFalse(
                any(f"$({o}_" in text for o in other),
                f"{env} uses another environment's settings",
            )

    def test_qa_and_prod_names_follow_infra_rule(self):
        """Infra's rule (Cristian): the QA and PROD names are the DEV names with QA or PROD for DEV."""
        config = config_variables()
        for env in ("QA", "PROD"):
            for key in (
                "ACA_POOL",
                "RESOURCE_GROUP",
                "ADO_SERVICE_CONNECTION",
                "FUNCTION_APP_NAME",
            ):
                expected = (
                    config[f"DEV_{key}"].replace("DEV", env).replace("dev", env.lower())
                )
                self.assertEqual(config[f"{env}_{key}"], expected, f"{env}_{key}")
            self.assertEqual(config[f"{env}_DEPLOYMENT_ENVIRONMENT"], env)
        self.assertEqual(config["DEV_ADO_SERVICE_CONNECTION"], "SP-AZ-AIP-FINOPS-DEV")

    def runs(self, name, branch, previous_succeeded=True):
        stage = self.stages(**ALL_ON)[name]
        return evaluate(
            stage["condition"], f"refs/heads/{branch}", {}, previous_succeeded
        )

    def test_dev_releases_from_main_or_a_branch_only_when_asked(self):
        """A merge into main releases to DEV; a branch only when the run is started by hand with RELEASE_BRANCH_TO_DEV
        ticked (testing before the merge). Off by default."""
        doc = yaml.safe_load(self.PATH.read_text())
        [param] = doc["parameters"]
        self.assertEqual(
            (param["name"], param["type"], param["default"]),
            ("RELEASE_BRANCH_TO_DEV", "boolean", False),
        )
        default, asked = (
            self.stages()["Release"],
            self.stages(run={"RELEASE_BRANCH_TO_DEV": True})["Release"],
        )
        for branch in ("feature/pipeline-trigger-and-test-deps", "feature/other"):
            self.assertFalse(
                evaluate(default["condition"], f"refs/heads/{branch}", {}, True), branch
            )
            self.assertTrue(
                evaluate(asked["condition"], f"refs/heads/{branch}", {}, True), branch
            )
        self.assertTrue(evaluate(default["condition"], "refs/heads/main", {}, True))
        self.assertFalse(
            evaluate(asked["condition"], "refs/heads/feature/x", {}, False)
        )  # only after Build succeeded

    def test_qa_and_prod_never_release_from_a_branch_even_when_asked(self):
        self.need_three_releases()
        stages = self.stages(run={"RELEASE_BRANCH_TO_DEV": True}, **ALL_ON)
        for name in ("Release_QA", "Release_PROD"):
            self.assertFalse(
                evaluate(stages[name]["condition"], "refs/heads/feature/x", {}, True),
                name,
            )
            self.assertTrue(
                evaluate(stages[name]["condition"], "refs/heads/main", {}, True), name
            )

    def test_which_branches_may_release(self):
        self.need_three_releases()
        self.assertTrue(self.runs("Release", "main"))
        self.assertFalse(self.runs("Release", "feature/pipeline-trigger-and-test-deps"))
        for name in ("Release_QA", "Release_PROD"):
            self.assertTrue(self.runs(name, "main"), name)
            self.assertFalse(
                self.runs(name, "feature/pipeline-trigger-and-test-deps"), name
            )  # never from a branch
            self.assertFalse(
                self.runs(name, "main", previous_succeeded=False), name
            )  # only after the last

    def test_qa_can_only_be_switched_on_with_the_template_parameters(self):
        if config_variables()["QA_RELEASE_ENABLED"].lower() == "true":
            self.assertTrue(
                three_releases_supported(),
                "QA is switched on but deployment-template.yml has no STAGE_NAME parameter: "
                "make the template change in docs/pipeline.md first",
            )


if __name__ == "__main__":
    unittest.main()


@unittest.skipUnless(
    shutil.which("bash") and os.name != "nt",
    "needs bash on Linux or macOS; the pipeline runs these on Linux (on Windows, bash can't see the "
    "stand-in commands put on the PATH)",
)
class RequirementsExport(unittest.TestCase):
    """export-requirements.sh writes api/requirements.txt from uv.lock, and --check fails if the two differ. Run here
    with a stand-in uv that prints a fixed export, in a copy of the repository layout."""

    def run_script(self, committed, exported, *args):
        with tempfile.TemporaryDirectory() as tmp:
            scripts = Path(tmp, "repo", "devops", "pipelines", "scripts")
            scripts.mkdir(parents=True)
            shutil.copy(PIPES / "scripts" / "export-requirements.sh", scripts)
            Path(tmp, "repo", "api").mkdir()
            req = Path(tmp, "repo", "api", "requirements.txt")
            if committed is not None:
                req.write_text(committed)
            bin_dir = Path(tmp, "bin")
            bin_dir.mkdir()
            Path(bin_dir, "uv").write_text(
                f"#!/usr/bin/env bash\necho \"$@\" > {tmp}/uv-args\nprintf '%s' '{exported}'\n"
            )
            os.chmod(Path(bin_dir, "uv"), 0o755)
            env = dict(os.environ, PATH=f"{bin_dir}:{os.environ['PATH']}")
            res = subprocess.run(
                ["bash", str(scripts / "export-requirements.sh"), *args],
                env=env,
                capture_output=True,
                text=True,
            )
            return (
                res,
                (req.read_text() if req.exists() else None),
                Path(tmp, "uv-args").read_text().split(),
            )

    def test_writes_the_runtime_packages_from_the_lock(self):
        res, written, args = self.run_script(None, "openpyxl==3.1.5\n")
        self.assertEqual((res.returncode, written), (0, "openpyxl==3.1.5\n"))
        for flag in (
            "export",
            "--format",
            "requirements.txt",
            "--locked",
            "--no-dev",
            "--no-header",
            "--system-certs",
        ):
            self.assertIn(
                flag, args
            )  # runtime packages only, from the lock as committed

    def test_check_passes_when_the_file_matches(self):
        res, _, _ = self.run_script("openpyxl==3.1.5\n", "openpyxl==3.1.5\n", "--check")
        self.assertEqual(res.returncode, 0, res.stdout)
        self.assertIn("matches uv.lock", res.stdout)

    def test_check_fails_with_instructions_when_the_file_drifted(self):
        res, written, _ = self.run_script(
            "openpyxl==3.1.4\n", "openpyxl==3.1.5\n", "--check"
        )
        self.assertEqual(res.returncode, 1)
        self.assertIn("differs from uv.lock", res.stdout)
        self.assertIn(
            "bash devops/pipelines/scripts/export-requirements.sh", res.stdout
        )
        self.assertEqual(
            written, "openpyxl==3.1.4\n"
        )  # --check never rewrites the file


class ProjectFile(unittest.TestCase):
    """pyproject.toml (uv) agrees with the pipelines and keeps the dependency guards."""

    @classmethod
    def setUpClass(cls):
        import tomllib

        cls.project = tomllib.loads((ROOT / "pyproject.toml").read_text())

    def names(self, specs):
        return {
            re.split(r"[<>=!~;\[ ]", s, maxsplit=1)[0].lower().replace("_", "-")
            for s in specs
        }

    def test_python_version_matches_the_pipelines_and_the_function_app(self):
        self.assertEqual(self.project["project"]["requires-python"], ">=3.11,<3.12")
        config = (PIPES / "finops" / "finops-config.yml").read_text()
        self.assertRegex(config, r"PYTHON_VERSION:\s*'3\.11'")

    def test_an_application_not_a_package_with_test_and_dev_groups(self):
        self.assertIs(self.project["tool"]["uv"]["package"], False)
        self.assertEqual(set(self.project["dependency-groups"]), {"test", "dev"})
        self.assertIn("pytest", self.names(self.project["dependency-groups"]["test"]))
        self.assertIn("ruff", self.names(self.project["dependency-groups"]["dev"]))

    def test_runtime_dependencies_and_their_guards(self):
        deps = self.project["project"]["dependencies"]
        self.assertIn(
            "azure-monitor-query>=1.4,<2", deps
        )  # 2.0 removed MetricsQueryClient
        self.assertNotIn(
            "xlsxwriter", self.names(deps)
        )  # the company proxy refuses its wheel file
        exported = (ROOT / "api" / "requirements.txt").read_text().splitlines()
        listed = self.names(
            line.strip()
            for line in exported
            if line.strip() and not line.lstrip().startswith(("#", "--"))
        )
        self.assertTrue(
            self.names(deps) <= listed, sorted(self.names(deps) - listed)
        )  # every runtime package exported
        for group in self.project["dependency-groups"].values():
            self.assertFalse(
                self.names(group) & listed - self.names(deps),
                "a test or dev package is in the Function App's requirements",
            )
