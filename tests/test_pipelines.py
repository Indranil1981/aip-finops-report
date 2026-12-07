"""Checks the Azure DevOps pipeline files (devops/pipelines), which follow the AI Platform's pipeline structure."""
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PIPES = ROOT / "devops" / "pipelines"
try:
    import yaml
except ImportError:  # PyYAML isn't a runtime dependency; these checks then run in a local environment only
    yaml = None


@unittest.skipUnless(yaml, "PyYAML not installed")
class PipelineFiles(unittest.TestCase):
    def load(self, path):
        return yaml.safe_load(path.read_text())

    def test_structure_matches_the_platform_layout(self):
        for rel in ("finops/finops-config.yml", "finops/deploy-finops-dev.yml", "finops/test-finops.yml",
                    "templates/test-template.yml", "templates/build-template.yml", "templates/deployment-template.yml",
                    "scripts/check-deployment.sh"):
            self.assertTrue((PIPES / rel).is_file(), rel)
        self.assertFalse((ROOT / "azure-pipelines.yml").exists(), "the old root pipeline file should be gone")

    def test_every_template_reference_resolves_and_gets_its_parameters(self):
        for pipeline in (PIPES / "finops").glob("*.yml"):
            doc = self.load(pipeline)
            if "stages" not in doc:
                continue
            for stage in doc["stages"]:
                target = (pipeline.parent / stage["template"]).resolve()
                self.assertTrue(target.is_file(), f"{pipeline.name} -> {stage['template']}")
                declared = {p["name"] for p in self.load(target)["parameters"]}
                self.assertEqual(set(stage.get("parameters", {})), declared, f"{pipeline.name} -> {target.name}")
            config_refs = [v["template"] for v in doc["variables"] if isinstance(v, dict) and "template" in v]
            self.assertEqual(config_refs, ["finops-config.yml"], pipeline.name)

    def test_config_defines_every_variable_the_pipelines_use(self):
        config = self.load(PIPES / "finops" / "finops-config.yml")["variables"]
        for pipeline in (PIPES / "finops").glob("*.yml"):
            used = set(re.findall(r"\$\(([A-Z][A-Z0-9_]+)\)", pipeline.read_text()))
            self.assertTrue(used <= set(config), f"{pipeline.name} uses undefined: {sorted(used - set(config))}")
        self.assertEqual(config["DEV_ACA_POOL"], "POOL-AIP-DEV")
        self.assertEqual(config["PYTHON_VERSION"], "3.11")

    def test_pools_tests_on_microsoft_hosted_build_and_release_self_hosted(self):
        test = (PIPES / "templates" / "test-template.yml").read_text()
        self.assertIn("vmImage: ubuntu-latest", test)              # tests need no private access
        self.assertNotIn("DownloadSecureFile@1", test)              # so no Zscaler step there
        for name in ("build-template.yml", "deployment-template.yml"):
            text = (PIPES / "templates" / name).read_text()
            self.assertIn("name: ${{ parameters.ACA_POOL }}", text, name)
            self.assertNotIn("vmImage", text, name)
            self.assertNotIn("DownloadSecureFile", text, name)   # the pool's machines already trust the proxy

    def test_build_targets_the_function_apps_python_and_release_uses_func_publish(self):
        build = (PIPES / "templates" / "build-template.yml").read_text()
        for flag in ("--python-version ${{ parameters.PYTHON_VERSION }}", "--implementation cp",
                     "--platform manylinux2014_x86_64", "--only-binary=:all:"):
            self.assertIn(flag, build)                               # packages match Azure, whatever the agent's Python
        self.assertNotIn("UsePythonVersion", build)
        release = (PIPES / "templates" / "deployment-template.yml").read_text()
        self.assertIn("func azure functionapp publish ${{ parameters.FUNCTION_APP_NAME }} --python --no-build", release)
        self.assertIn("az functionapp deployment source config-zip", release)   # fallback without Core Tools
        self.assertIn("scripts/check-deployment.sh", release)
        for path in PIPES.rglob("*.yml"):
            self.assertNotRegex(path.read_text(), r"(?m)^\s*-\s*group:", path.name)

    def test_release_triggers_on_main_for_any_code_change(self):
        trig = self.load(PIPES / "finops" / "deploy-finops-dev.yml")["trigger"]
        self.assertEqual(trig["branches"]["include"], ["main"])
        paths = trig["paths"]["include"]
        for folder in ("api", "tests", "tools", "devops"):
            self.assertIn(folder, paths)                       # a plain folder covers its sub-folders
        self.assertFalse(any("*" in p for p in paths), paths)   # "api/*" would miss api/chargeback/...
        self.assertEqual(self.load(PIPES / "finops" / "test-finops.yml")["trigger"], "none")   # PRs: branch policy

    def test_packages_come_only_from_requirements_files(self):
        self.assertTrue((ROOT / "devops" / "requirements-dev.txt").is_file())    # pipeline-only file lives under devops/
        self.assertFalse((ROOT / "requirements-dev.txt").exists())
        for path in PIPES.rglob("*.yml"):
            for line in path.read_text().splitlines():
                cmd = line.strip()
                if cmd.startswith("pip install") and "--upgrade pip" not in cmd:
                    extra = [w for w in cmd.split()[2:] if not w.startswith("-") and not w.endswith(".txt")
                             and not w.startswith('"') and "=" not in w]
                    self.assertEqual(extra, [], f"{path.name}: package installed outside a requirements file: {cmd}")
        test = (PIPES / "templates" / "test-template.yml").read_text()
        self.assertIn("-r api/requirements.txt -r devops/requirements-dev.txt", test)


@unittest.skipUnless(shutil.which("bash"), "bash not available")
class HealthCheckScript(unittest.TestCase):
    """Runs check-deployment.sh with stand-in az and curl commands."""

    def run_script(self, curl_succeeds_on):
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "az").write_text("#!/usr/bin/env bash\necho func-test.azurewebsites.net\n")
            Path(tmp, "curl").write_text(
                "#!/usr/bin/env bash\n"
                f"n=$(( $(cat {tmp}/count 2>/dev/null || echo 0) + 1 )); echo $n > {tmp}/count\n"
                f"echo \"$@\" >> {tmp}/calls\n"
                f"if [ $n -ge {curl_succeeds_on} ]; then echo '{{\"status\":\"ok\"}}'; exit 0; fi; exit 22\n")
            Path(tmp, "sleep").write_text("#!/usr/bin/env bash\nexit 0\n")
            for f in ("az", "curl", "sleep"):
                os.chmod(Path(tmp, f), 0o755)
            bundle = Path(tmp, "ca.pem"); bundle.write_text("cert")
            env = dict(os.environ, PATH=f"{tmp}:{os.environ['PATH']}")
            r = subprocess.run(["bash", str(PIPES / "scripts" / "check-deployment.sh"), "rg", "app", str(bundle)],
                               capture_output=True, text=True, env=env)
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

    def test_fails_after_six_attempts_with_a_clear_error(self):
        r, calls = self.run_script(curl_succeeds_on=99)
        self.assertEqual(r.returncode, 1)
        self.assertEqual(calls.count("/api/health"), 6)
        self.assertIn("did not answer its health check", r.stdout)


if __name__ == "__main__":
    unittest.main()
