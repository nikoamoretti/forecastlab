import hashlib
import json
from pathlib import Path

import httpx
import pytest
import yaml


@pytest.mark.parametrize("name", [".env", "apps/api/.env.production", "data/local/credentials.json", "data/forecastlab.db", "tests/test_api.py"])
def test_api_release_excludes_private_and_test_files(name):
    from scripts.vercel_release import included
    assert not included(name, web=False)


def test_web_release_isolates_repository_root_and_secrets():
    from scripts.vercel_release import included
    assert included("apps/web/app/page.tsx", web=True)
    assert not included("apps/api/forecastlab_api/main.py", web=True)
    assert not included("apps/web/.env.local", web=True)
    assert not included("apps/web/e2e/autopilot.spec.ts", web=True)


def _vercel(handler):
    from scripts.vercel_release import VercelProject
    project = VercelProject("project", "token", "team")
    project.client.close()
    project.client = httpx.Client(base_url="https://api.vercel.com", transport=httpx.MockTransport(handler))
    return project


def test_release_uploads_each_file_once_and_the_deployment_names_files_by_digest(monkeypatch):
    from scripts import vercel_release

    files = [{"file": "vercel.json", "data": b'{"regions": ["fra1"]}'}, {"file": "app.py", "data": b"x" * 4000},
             {"file": "a/__init__.py", "data": b""}, {"file": "b/__init__.py", "data": b""}]
    monkeypatch.setattr(vercel_release, "source_files", lambda root, web: files)
    monkeypatch.setattr(vercel_release.subprocess, "check_output", lambda *args, **kwargs: "c" * 40 + "\n")
    uploads, created = [], []

    def handler(request):
        if request.url.path == "/v2/files":
            assert request.method == "POST" and request.url.params["teamId"] == "team"
            digest, size = hashlib.sha1(request.content).hexdigest(), str(len(request.content))
            assert request.headers["x-vercel-digest"] == request.headers["x-now-digest"] == digest
            assert request.headers.get_list("content-length") == [size] and request.headers["x-now-size"] == size
            assert request.headers["content-type"] == "application/octet-stream"
            uploads.append(request.content)
            return httpx.Response(200, json={"urls": []})
        if request.url.path == "/v9/projects/project":
            return httpx.Response(200, json={"name": "forecastlab-api", "targets": {"production": {"id": "live"}}})
        assert request.method == "POST" and request.url.path == "/v13/deployments"
        created.append(json.loads(request.content))
        return httpx.Response(200, json={"id": "dpl_new", "readyState": "READY", "url": "new.vercel.app"})

    project = _vercel(handler)
    bundle = project.prepare(Path("."), web=False)
    assert sorted(uploads) == sorted([b"", b'{"regions": ["fra1"]}', b"x" * 4000])  # the two empty files are one upload
    assert not created  # preparing a bundle creates no deployment
    assert project.stage(Path("."), bundle, web=False)["id"] == "dpl_new"
    body = created[0]
    assert body["regions"] == ["fra1"] and body["meta"] == {"githubCommitSha": "c" * 40}
    assert body["files"] == [{"file": f["file"], "sha": hashlib.sha1(f["data"]).hexdigest(), "size": len(f["data"])}
                             for f in files]
    assert len(json.dumps(body)) < 2000  # file contents travel in the uploads, never in this call
    project.client.close()


def test_a_refused_vercel_call_says_why_and_a_refused_upload_is_not_sent_again():
    calls = []

    def handler(request):
        calls.append(request.url.path)
        if request.url.path == "/v2/files":
            return httpx.Response(403, json={"error": {"code": "forbidden", "message": "Not authorized"}})
        return httpx.Response(400, json={"error": {"code": "bad_request", "message": "Request body too large\n<b>"}})

    project = _vercel(handler)
    with pytest.raises(RuntimeError, match=r"^vercel_api_failed:POST:/v2/files:403:forbidden:Not authorized$"):
        project.upload(b"data", "0" * 40)
    assert calls == ["/v2/files"]
    with pytest.raises(RuntimeError, match=r"^vercel_api_failed:POST:/v13/deployments:400:bad_request:Request body too largeb$"):
        project.request("/v13/deployments", method="POST", body={})
    # a call that reads production settings logs the status and code only, never Vercel's message
    with pytest.raises(RuntimeError, match=r"^vercel_api_failed:GET:/v10/projects/project/env:400:bad_request$"):
        project.request("/v10/projects/project/env")
    project.client.close()


def test_an_upload_is_sent_again_after_a_server_error_and_gives_up_after_three():
    answers = [httpx.Response(502), httpx.Response(200, json={})]
    project = _vercel(lambda request: answers.pop(0))
    project.upload(b"data", "0" * 40, wait=0)
    assert not answers
    answers.extend(httpx.Response(503, json={"error": {"code": "unavailable"}}) for _ in range(4))
    with pytest.raises(RuntimeError, match=r"^vercel_api_failed:POST:/v2/files:503:unavailable$"):
        project.upload(b"data", "0" * 40, wait=0)
    assert len(answers) == 1
    project.client.close()


class _ReleaseClient:
    """A stand-in for one Vercel project that records what the release asks of it."""

    def __init__(self, name, order, *, bundle=None, live=None, environment=None):
        self.name, self.order, self.client = name, order, self
        self.bundle, self.live, self.readable = bundle or {"files": [], "config": {}}, live or {}, environment

    def prepare(self, root, *, web):
        self.order.append(("prepare", self.name))
        return self.bundle

    def environment(self):
        self.order.append(("environment", self.name))
        if self.readable is None:
            raise RuntimeError("release_credential_unavailable:DATABASE_URL_UNPOOLED")
        return self.readable

    def production_files(self):
        self.order.append(("production_files", self.name))
        return self.live

    def stage(self, root, bundle, *, web):
        self.order.append(("stage", self.name))
        return {"id": self.name, "url": self.name + ".vercel.app"}

    def smoke(self, deployment, path, expected):
        self.order.append(("smoke", self.name, path))

    def promote(self, deployment):
        self.order.append(("promote", self.name))

    def close(self):
        self.order.append(("close", self.name))


def _bundle(**digests):
    return {"config": {}, "files": [{"file": name, "sha": digest, "size": 1} for name, digest in {
        "alembic.ini": "ini", "alembic/versions/0001.py": "one", "data/track_record.json": "today", **digests}.items()]}


def test_the_committed_release_bundles_fit_the_reviewed_size():
    # Fails here, before a merge, when a bundle outgrows BUNDLE_LIMIT; the release would refuse it too.
    from scripts.release_cloud import ROOT
    from scripts.vercel_release import BUNDLE_LIMIT, source_files

    if not (ROOT / ".git").exists():
        pytest.skip("not a git checkout")
    for web in (False, True):
        files = source_files(ROOT, web=web)
        assert any(f["file"] == "vercel.json" for f in files)
        assert all(isinstance(f["data"], bytes) for f in files)
        assert sum(len(f["data"]) for f in files) <= BUNDLE_LIMIT




class _FakeProject:
    def __init__(self, name: str, log: list[str], fail_smoke: str = ""):
        self.name, self.log, self.fail_smoke = name, log, fail_smoke
        self.client = httpx.Client()

    def prepare(self, root, *, web):
        self.log.append(f"{self.name}:prepare")
        return {"files": [], "config": {}}

    def stage(self, root, bundle, *, web):
        self.log.append(f"{self.name}:stage")
        return {"id": self.name, "url": f"{self.name}.vercel.app"}

    def smoke(self, deployment, path, expected):
        self.log.append(f"{self.name}:smoke{path}={expected}")
        if path == self.fail_smoke:
            raise RuntimeError(f"staged_smoke_failed:{path}:500")

    def promote(self, deployment):
        self.log.append(f"{self.name}:promote")


def test_a_release_checks_both_staged_deployments_before_it_promotes_either():
    from scripts.release_cloud import release_with_clients

    log: list[str] = []
    release_with_clients(_FakeProject("api", log), _FakeProject("web", log))
    assert log == ["api:prepare", "web:prepare", "api:stage", "web:stage", "api:smoke/health=200",
                   "api:smoke/api/track-record=401", "web:smoke/login=200", "web:smoke/api/track-record=200",
                   "api:promote", "web:promote"]


def test_a_failed_staged_check_leaves_production_as_it_was():
    from scripts.release_cloud import release_with_clients

    log: list[str] = []
    with pytest.raises(RuntimeError, match="staged_smoke_failed"):
        release_with_clients(_FakeProject("api", log), _FakeProject("web", log, fail_smoke="/api/track-record"))
    assert not [step for step in log if step.endswith(":promote")]


def _workflow(name):
    return yaml.safe_load((Path(__file__).resolve().parents[1] / ".github" / "workflows" / name).read_text())


def test_ci_skips_default_branch_pushes_only_because_the_release_runs_the_same_checks():
    ci, release = _workflow("ci.yml"), _workflow("release.yml")
    events = ci[True]  # YAML reads the key `on` as true
    assert events["push"]["branches-ignore"] == release[True]["push"]["branches"] == ["grok/forecastlab-mvp"]
    assert release["jobs"]["checks"]["uses"] == "./.github/workflows/ci.yml"
    assert release["jobs"]["release"]["needs"] == "checks"
    # Pull requests and calls keep running on everything, and a release's own checks are never cancelled.
    assert events["pull_request"] is None and "workflow_call" in events and "workflow_dispatch" in events
    assert ci["concurrency"]["cancel-in-progress"] == (
        "${{ github.ref != format('refs/heads/{0}', github.event.repository.default_branch) }}")
    assert ci["concurrency"]["group"] != release["concurrency"]["group"]


def test_ci_skips_exactly_what_a_daily_run_commits_and_the_finish_step_starts_it():
    steps = {step.get("name"): step for step in _workflow("daily-run.yml")["jobs"]["step"]["steps"]}
    added = next(line.split()[2:] for line in steps["Commit and push"]["run"].splitlines() if line.strip().startswith("git add "))
    ignored = _workflow("ci.yml")[True]["push"]["paths-ignore"]
    assert {path.removesuffix("/**") for path in ignored} == {"daily-run-request.json", *added}
    assert "gh workflow run ci.yml" in steps["Run CI on the branch"]["run"]
