"""Checks the Azure DevOps pipeline files (devops/pipelines), which follow the AI Platform's pipeline structure."""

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

    def test_every_template_reference_resolves_and_gets_its_parameters(self):
        for pipeline in (PIPES / "finops").glob("*.yml"):
            doc = self.load(pipeline)
            if "stages" not in doc:
                continue
            for stage in doc["stages"]:
                target = (pipeline.parent / stage["template"]).resolve()
                self.assertTrue(
                    target.is_file(), f"{pipeline.name} -> {stage['template']}"
                )
                params = self.load(target)["parameters"]
                declared = {p["name"] for p in params}
                required = {p["name"] for p in params if "default" not in p}
                given = set(stage.get("parameters", {}))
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
            used = set(re.findall(r"\$\(([A-Z][A-Z0-9_]+)\)", pipeline.read_text()))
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

    def test_tests_with_coverage_and_lint_on_every_run(self):
        test = (PIPES / "templates" / "test-template.yml").read_text()
        self.assertIn("uv run --no-sync pytest", test)
        self.assertIn("--cov-fail-under=${{ parameters.COVERAGE_MINIMUM }}", test)
        self.assertIn("PublishTestResults@2", test)
        self.assertIn("PublishCodeCoverageResults@2", test)
        self.assertIn("uv run --no-sync ruff check .", test)
        self.assertIn("uv run --no-sync ruff format --check .", test)
        for pipeline in (
            "test-finops.yml",
            "deploy-finops-dev.yml",
            "deploy-finops-qa.yml",
            "deploy-finops-prod.yml",
        ):
            stages = [
                s["template"] for s in self.load(PIPES / "finops" / pipeline)["stages"]
            ]
            self.assertEqual(
                stages[0], "../templates/test-template.yml", pipeline
            )  # tests and lint gate every run

    def test_pull_requests_and_a_weekly_run_get_the_security_scan_and_gate(self):
        pr = self.load(PIPES / "finops" / "test-finops.yml")
        stages = [s["template"] for s in pr["stages"]]
        self.assertEqual(
            stages,
            [
                "../templates/test-template.yml",
                "../templates/security-scan-template.yml",
            ],
        )
        schedule = pr["schedules"][0]
        self.assertEqual(
            (schedule["cron"], schedule["branches"]["include"], schedule["always"]),
            ("0 0 * * 0", ["main"], True),
        )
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
        )  # uv in the test and lint jobs, the build install
        test = (PIPES / "templates" / "test-template.yml").read_text()
        self.assertIn("uv sync --locked --group test", test)
        self.assertIn("uv sync --locked --only-group dev", test)
        self.assertIn(
            "bash devops/pipelines/scripts/export-requirements.sh --check", test
        )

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


def expand_stages(pipeline_path):
    """Expands the pipeline's stage templates as Azure DevOps does: ${{ parameters.X }} replaced by the values passed."""
    doc = yaml.safe_load(pipeline_path.read_text())
    stages = []
    for call in doc["stages"]:
        text = (pipeline_path.parent / call["template"]).resolve().read_text()
        for name, value in call.get("parameters", {}).items():
            text = text.replace("${{ parameters." + name + " }}", str(value))
        stages += yaml.safe_load(text)["stages"]
    return stages


def evaluate(expr, branch, variables, dependencies_succeeded):
    """Evaluates the stage-condition expressions used here: and(), in(), eq(), succeeded(), variables['X']."""
    expr = expr.strip()
    if expr == "succeeded()":
        return dependencies_succeeded
    if expr.startswith("variables["):
        key = expr[len("variables['") : -2]
        return branch if key == "Build.SourceBranch" else variables.get(key, "")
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
    if name == "eq":
        return str(vals[0]).lower() == str(vals[1]).lower()
    if name == "in":
        return str(vals[0]).lower() in [str(v).lower() for v in vals[1:]]
    raise ValueError(name)


class ReleasePipelines(unittest.TestCase):
    """One pipeline per environment, as the platform's other pipelines: DEV on merge into main; QA and PROD started
    manually, releasing from main only. Each runs Test, Build and Release with its own environment's settings."""

    def setUp(self):
        self.config = yaml.safe_load(
            (PIPES / "finops" / "finops-config.yml").read_text()
        )["variables"]

    def pipeline(self, env):
        path = PIPES / "finops" / f"deploy-finops-{env.lower()}.yml"
        return yaml.safe_load(path.read_text()), {
            s["stage"]: s for s in expand_stages(path)
        }

    def test_dev_on_merge_qa_and_prod_manual(self):
        dev, _ = self.pipeline("DEV")
        self.assertEqual(dev["trigger"]["branches"]["include"], ["main"])
        for env in ("QA", "PROD"):
            doc, _ = self.pipeline(env)
            self.assertEqual(
                (doc["trigger"], doc["pr"]), ("none", "none"), env
            )  # no automatic promotion

    def test_each_pipeline_tests_builds_and_releases_its_own_environment(self):
        for env in ("DEV", "QA", "PROD"):
            _, stages = self.pipeline(env)
            self.assertEqual(list(stages), ["Test", "Build", "Release"], env)
            self.assertEqual(
                stages["Build"]["jobs"][0]["pool"]["name"], f"$({env}_ACA_POOL)", env
            )
            release = stages["Release"]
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

    def test_each_environment_has_its_settings(self):
        for env in ("DEV", "QA", "PROD"):
            for key in (
                "ACA_POOL",
                "RESOURCE_GROUP",
                "ADO_SERVICE_CONNECTION",
                "FUNCTION_APP_NAME",
                "DEPLOYMENT_ENVIRONMENT",
            ):
                self.assertTrue(self.config[f"{env}_{key}"], f"{env}_{key}")
        self.assertEqual(
            self.config["DEV_ADO_SERVICE_CONNECTION"], "SP-AZ-AIP-FINOPS-DEV"
        )
        self.assertEqual(
            (
                self.config["QA_DEPLOYMENT_ENVIRONMENT"],
                self.config["PROD_DEPLOYMENT_ENVIRONMENT"],
            ),
            ("QA", "PROD"),
        )

    def runs(self, env, branch):
        _, stages = self.pipeline(env)
        return evaluate(
            stages["Release"]["condition"], f"refs/heads/{branch}", {}, True
        )

    def test_which_branches_may_release(self):
        self.assertTrue(self.runs("DEV", "main"))
        self.assertTrue(
            self.runs("DEV", "feature/pipeline-trigger-and-test-deps")
        )  # temporary, for testing
        self.assertFalse(self.runs("DEV", "feature/other"))
        for env in ("QA", "PROD"):
            self.assertTrue(self.runs(env, "main"), env)
            self.assertFalse(
                self.runs(env, "feature/pipeline-trigger-and-test-deps"), env
            )  # never from a branch
        _, stages = self.pipeline("PROD")
        self.assertFalse(
            evaluate(stages["Release"]["condition"], "refs/heads/main", {}, False)
        )  # Build must succeed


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
