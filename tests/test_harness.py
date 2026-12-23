"""The rung 0-2 harness: configs, prompt templates, the client, the runner, metrics and the report.
No real model: a tiny OpenAI-compatible streaming server (standard library) plays the model."""

import json
import threading
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
import yaml

from boarding_pass.analysis import metrics as m
from boarding_pass.analysis.report import build_report, write_report
from boarding_pass.cli import main
from boarding_pass.config import ConfigError, load_experiment, resolve
from boarding_pass.harness.prompt import (IDENTITY_KEYS, PromptError, load_identity, read_template,
                                          render_messages, render_write_tools)
from boarding_pass.harness.run import RunError, read_trials_parquet, run_experiment
from boarding_pass.llm.client import LLMClient, split_reasoning
from boarding_pass.tasks.store import load_tasks
from boarding_pass.tools.signatures import WRITE_TOOLS
from test_grading import gold_reply

REPO = Path(__file__).resolve().parents[1]
RUNG0 = REPO / "prompts" / "rung0.md"
DEV = {t.id: t for t in load_tasks("dev")}
IDENTITY = {k: f"Example{k.title().replace('_', '')}" for k in IDENTITY_KEYS}  # invented values


@pytest.fixture
def identity_file(tmp_path):
    path = tmp_path / "identity.yaml"
    path.write_text(yaml.safe_dump(IDENTITY), encoding="utf-8")
    return path


# --- the fake OpenAI-compatible server --------------------------------------------------------------

class FakeServer:
    """Behaviours are queued per marker (a string found in the last message): {"text": ..., "finish":
    "stop", "usage": True, "reasoning": None} or {"status": 500}. The last behaviour of a queue repeats."""

    def __init__(self):
        self.script: dict[str, list[dict]] = {}
        self.requests: list[dict] = []
        server = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _json(self, status, body):
                data = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                if self.path.endswith("/models"):
                    self._json(200, {"object": "list", "data": [{"id": "fake-model", "object": "model",
                                                                 "created": 0, "owned_by": "test"}]})
                else:
                    self._json(404, {"error": {"message": "not found"}})

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                server.requests.append(body)
                behaviour = server.next_behaviour(body["messages"][-1]["content"])
                if behaviour.get("status"):
                    self._json(behaviour["status"], {"error": {"message": "boom", "type": "server_error"}})
                    return
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()

                def send(choices, usage=None):
                    chunk = {"id": "c1", "object": "chat.completion.chunk", "created": 0, "model": "fake-model",
                             "choices": choices}
                    if usage is not None:
                        chunk["usage"] = usage
                    self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())

                send([{"index": 0, "delta": {"role": "assistant", "content": ""}, "finish_reason": None}])
                if behaviour.get("reasoning"):
                    send([{"index": 0, "delta": {"reasoning_content": behaviour["reasoning"]}, "finish_reason": None}])
                text = behaviour["text"]
                for i in range(0, len(text), 40):
                    send([{"index": 0, "delta": {"content": text[i:i + 40]}, "finish_reason": None}])
                send([{"index": 0, "delta": {}, "finish_reason": behaviour.get("finish", "stop")}])
                if behaviour.get("usage", True) and body.get("stream_options", {}).get("include_usage"):
                    send([], {"prompt_tokens": 1000, "completion_tokens": 50, "total_tokens": 1050,
                              "completion_tokens_details": {"reasoning_tokens": 7}})
                self.wfile.write(b"data: [DONE]\n\n")

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}/v1"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def next_behaviour(self, content: str) -> dict:
        for marker, queue in self.script.items():
            if marker in content:
                return queue.pop(0) if len(queue) > 1 else queue[0]
        return {"text": "no script for this prompt"}


@pytest.fixture
def fake_server():
    server = FakeServer()
    server.thread.start()
    yield server
    server.httpd.shutdown()
    server.httpd.server_close()


def experiment(url, **changes):
    data = {"name": "e2e", "rung": 0, "prompt": "prompts/rung0.md", "split": "dev",
            "task_ids": ["dev-0001", "dev-0006", "dev-0025"], "trials": 3,
            "model": {"name": "fake", "base_url": url, "model": "fake-model", "max_tokens": 512,
                      "sampling": {"temperature": 0.7, "top_k": 20}}}
    data.update(changes)
    return resolve(data)


def fast_client(model):
    return LLMClient(model, backoff_s=(0, 0, 0))


def wrong_card(task):
    return gold_reply(task, actions=[{"tool": "escalate_to_human", "args": {"reason_code": "legal", "summary": "x"}}])


# --- end to end ---------------------------------------------------------------------------------------

def test_run_end_to_end_and_resume(fake_server, identity_file, tmp_path):
    t1, t6, t25 = DEV["dev-0001"], DEV["dev-0006"], DEV["dev-0025"]
    fake_server.script = {
        t1.message: [{"text": gold_reply(t1)},
                     {"text": "<think>The fee is early, 45 + 40.</think>\n" + gold_reply(t1, style=1)},
                     {"text": "I can move your flight. The total is", "finish": "length", "usage": False}],
        t6.message: [{"text": gold_reply(t6)}, {"text": wrong_card(t6)}, {"status": 500},
                     {"text": gold_reply(t6), "reasoning": "credit is 110 percent"}],
        t25.message: [{"text": gold_reply(t25)}, {"status": 500}, {"status": 500}, {"status": 500}, {"status": 500},
                      {"text": gold_reply(t25)}],
    }
    cfg = experiment(fake_server.url)
    printed = []
    run_dir = run_experiment(cfg, ["trials=3"], runs_dir=tmp_path / "runs", identity_path=identity_file,
                             client_factory=fast_client, out=printed.append)
    assert run_dir.name == f"{date.today().isoformat()}-e2e-{cfg.config_hash()}"
    for name in ("config.resolved.yaml", "meta.json", "calls.jsonl", "trials.jsonl", "trials.parquet"):
        assert (run_dir / name).exists(), name
    assert len(printed) == 9 and printed[0].startswith("dev-0001  trial 1  yes")

    meta_text = (run_dir / "meta.json").read_text()
    meta = json.loads(meta_text)
    assert meta["server_models"]["data"][0]["id"] == "fake-model"
    assert meta["prompt_sha256"] and meta["sections_sha256"] and meta["corpus_manifest_sha256"]
    assert set(meta["versions"]) == {"python", "openai", "duckdb"} and "git_dirty" in meta
    assert meta["sessions"][0]["overrides"] == ["trials=3"] and meta["sessions"][0]["ended_at"]
    assert not any(v in meta_text for v in IDENTITY.values())  # identity values never in meta
    calls = [json.loads(line) for line in (run_dir / "calls.jsonl").read_text().splitlines()]
    assert len(calls) == 9 and IDENTITY["AIRLINE"] in json.dumps(calls[0]["request"])  # the real prompt
    assert calls[0]["request"]["extra_body"] == {"top_k": 20} and calls[0]["request"]["temperature"] == 0.7

    rows = {(r["task_id"], r["trial"]): r for r in read_trials_parquet(run_dir / "trials.parquet")}
    assert len(rows) == 9
    assert rows["dev-0001", 1]["resolution_correct"] and rows["dev-0001", 1]["prompt_tokens"] == 1000
    assert rows["dev-0001", 2]["resolution_correct"]  # the <think> block is not graded
    assert calls[1]["reasoning"] == "The fee is early, 45 + 40." and calls[1]["answer"].startswith("Here is")
    cut = rows["dev-0001", 3]
    assert cut["finish_reason"] == "length" and not cut["card_valid"] and cut["prompt_tokens"] is None
    assert rows["dev-0006", 2]["resolution_correct"] is False and rows["dev-0006", 2]["extra"]
    assert rows["dev-0006", 3]["attempts"] == 2 and rows["dev-0006", 3]["resolution_correct"]
    assert calls[5]["reasoning"] == "credit is 110 percent"
    infra = rows["dev-0025", 2]
    assert infra["attempts"] == 4 and infra["infra_error"].startswith("HTTP 500")
    assert infra["resolution_correct"] is None and infra["missing"] is None
    assert len(fake_server.requests) == 13  # 9 trials + 1 retry + 3 retries

    report = write_report(run_dir)
    first = report.splitlines()[0]
    assert first.startswith("**WARNING: 1 trial(s) ended in an infra error")
    assert "| success rate | 0.750 (6/8 trials) |" in report
    assert "| pass^1 | 0.778 (3 tasks) |" in report  # (2/3 + 2/3 + 2/2) / 3
    assert "| pass^3 | 0.000 (2 tasks; 1 with < 3 graded trials left out) |" in report
    assert "| card valid | 0.875 (7/8 trials) |" in report
    assert "| finish_reason length (cut off) | 1 |" in report
    assert "| EUR per task | 0.0000 |" in report
    assert "dev-0025 trial 2: HTTP 500" in report
    assert (run_dir / "report.md").read_text() == report

    # resume: only the infra-error trial runs again
    with pytest.raises(RunError, match="exists"):
        run_experiment(cfg, runs_dir=tmp_path / "runs", identity_path=identity_file, client_factory=fast_client)
    with pytest.raises(RunError, match="differs"):
        run_experiment(experiment(fake_server.url, trials=2), resume=run_dir, identity_path=identity_file,
                       client_factory=fast_client)
    before = len(fake_server.requests)
    printed.clear()
    run_experiment(cfg, resume=run_dir, identity_path=identity_file, client_factory=fast_client, out=printed.append)
    assert len(fake_server.requests) == before + 1 and len(printed) == 2  # "resuming ..." + one trial
    rows = read_trials_parquet(run_dir / "trials.parquet")
    assert len(rows) == 9 and all(r["infra_error"] is None for r in rows)
    report = write_report(run_dir)
    assert not report.startswith("**WARNING") and "| success rate | 0.778 (7/9 trials) |" in report
    assert "| pass^3 | 0.333 (3 tasks) |" in report
    assert len(json.loads((run_dir / "meta.json").read_text())["sessions"]) == 2


def test_concurrency_runs_every_trial(fake_server, identity_file, tmp_path):
    t1 = DEV["dev-0001"]
    fake_server.script = {t1.message: [{"text": gold_reply(t1)}]}
    cfg = experiment(fake_server.url, task_ids=["dev-0001"], trials=4, concurrency=3)
    run_dir = run_experiment(cfg, runs_dir=tmp_path, identity_path=identity_file, client_factory=fast_client,
                             out=lambda s: None)
    rows = read_trials_parquet(run_dir / "trials.parquet")
    assert [r["trial"] for r in rows] == [1, 2, 3, 4] and all(r["resolution_correct"] for r in rows)


def test_missing_identity_fails_before_any_call(tmp_path, identity_file):
    made = []

    def factory(model):
        made.append(model)
        raise AssertionError("no client may be made")

    cfg = experiment("http://127.0.0.1:9/v1")
    with pytest.raises(PromptError, match="identity file not found"):
        run_experiment(cfg, runs_dir=tmp_path / "runs", identity_path=tmp_path / "none.yaml", client_factory=factory)
    partial = tmp_path / "partial.yaml"
    partial.write_text(yaml.safe_dump({k: v for k, v in IDENTITY.items() if k != "CARRIER_MT"}))
    with pytest.raises(PromptError, match="CARRIER_MT") as err:
        run_experiment(cfg, runs_dir=tmp_path / "runs", identity_path=partial, client_factory=factory)
    assert not any(v in str(err.value) for v in IDENTITY.values())
    assert made == [] and not (tmp_path / "runs").exists()


def test_unknown_task_ids_fail(identity_file, tmp_path):
    with pytest.raises(RunError, match="dev-9999"):
        run_experiment(experiment("http://x/v1", task_ids=["dev-9999"]), runs_dir=tmp_path,
                       identity_path=identity_file)


def test_limit_takes_the_first_tasks(fake_server, identity_file, tmp_path):
    fake_server.script = {}
    cfg = experiment(fake_server.url, task_ids=None, trials=1, limit=2)
    run_dir = run_experiment(cfg, runs_dir=tmp_path, identity_path=identity_file, client_factory=fast_client,
                             out=lambda s: None)
    assert [r["task_id"] for r in read_trials_parquet(run_dir / "trials.parquet")] == ["dev-0001", "dev-0002"]


def test_cli_run_and_report(fake_server, identity_file, tmp_path, capsys):
    t1 = DEV["dev-0001"]
    fake_server.script = {t1.message: [{"text": gold_reply(t1)}]}
    configs = tmp_path / "configs"
    (configs / "models").mkdir(parents=True)
    (configs / "experiments").mkdir()
    (configs / "models" / "fake.yaml").write_text(yaml.safe_dump(
        {"name": "fake", "base_url": fake_server.url, "model": "fake-model", "max_tokens": 256}))
    exp = configs / "experiments" / "cli.yaml"
    exp.write_text(yaml.safe_dump({"name": "cli", "rung": 0, "model": "fake", "prompt": "prompts/rung0.md",
                                   "split": "dev", "task_ids": ["dev-0001", "dev-0002"], "trials": 2}))
    runs = tmp_path / "runs"
    args = ["run", str(exp), "--set", "trials=1", "--limit", "1", "--runs-dir", str(runs), "--identity", str(identity_file)]
    assert main(args) == 0
    out = capsys.readouterr().out
    assert "dev-0001  trial 1  yes" in out and "# Run report: cli" in out and "| success rate | 1.000 (1/1 trials)" in out
    (run_dir,) = runs.iterdir()
    saved = yaml.safe_load((run_dir / "config.resolved.yaml").read_text())
    assert saved["trials"] == 1 and saved["limit"] == 1 and saved["model"]["base_url"] == fake_server.url
    assert json.loads((run_dir / "meta.json").read_text())["sessions"][0]["overrides"] == ["trials=1", "limit=1"]
    assert main(args) == 1 and "--resume" in capsys.readouterr().err
    assert main(args + ["--resume", str(run_dir)]) == 0
    assert main(["report", str(run_dir), "--compare", str(run_dir)]) == 0
    out = capsys.readouterr().out
    assert "Compared with" in out and "| success rate | 1.000 | 1.000 | +0.000 | [0.000, 0.000] | no |" in out
    assert main(["report", str(tmp_path)]) == 1


# --- prompt templates -----------------------------------------------------------------------------------

def test_rung0_renders_every_dev_task_without_notice_text():
    for task in DEV.values():
        system, user = render_messages(RUNG0, task, IDENTITY)
        assert system["role"] == "system" and user["role"] == "user"
        assert task.message in user["content"]
        assert "{{" not in system["content"] + user["content"]
        assert "INVENTED FOR THIS PROJECT" not in system["content"] + user["content"]


def test_every_slot(tmp_path):
    tpl = tmp_path / "t.md"
    tpl.write_text("===system===\nTools:\n{{write_tools}}\n{{ doc:fees }}\n===user===\n{{case_file}}\n--\n{{message}}\n")
    system, user = render_messages(tpl, DEV["dev-0001"], IDENTITY)
    assert "change_flight\n  Move tickets to another flight: new tickets replace the old ones.\n  - booking_ref: string" in system["content"]
    assert "\n## Fees and deadlines\n" in system["content"] and "flight-change-online-early:" in system["content"]
    assert '"tool": "get_current_date"' in user["content"] and user["content"].endswith(DEV["dev-0001"].message)


@pytest.mark.parametrize("body, error", [
    ("===system===\n{{nope}}\n===user===\nx", "unknown slot {{nope}}"),
    ("===system===\n{{doc:no-such-doc}}\n===user===\nx", "unknown document"),
    ("===system===\nonly a system part", "needs one ===system==="),
    ("preamble\n===system===\na\n===user===\nb", "text before"),
])
def test_template_errors(tmp_path, body, error):
    tpl = tmp_path / "t.md"
    tpl.write_text(body)
    with pytest.raises(PromptError, match=error.replace("{", r"\{").replace("}", r"\}")):
        render_messages(tpl, DEV["dev-0001"], IDENTITY)


def test_read_template_parts():
    parts = read_template(RUNG0)
    assert set(parts) == {"system", "user"} and "{{case_file}}" in parts["user"]


def test_identity_replaced_in_case_file_and_message():
    task = DEV["dev-0001"].model_copy(update={"message": "I fly with {AIRLINE} on {CARRIER_HU}9001."})
    system, user = render_messages(RUNG0, task, IDENTITY)
    assert f"I fly with {IDENTITY['AIRLINE']} on {IDENTITY['CARRIER_HU']}9001." in user["content"]
    case_part = user["content"].split("Customer message:")[0]
    assert IDENTITY["CARRIER_HU"] in case_part  # flight numbers in the case file
    assert "{CARRIER" not in user["content"] and "{AIRLINE}" not in system["content"]


def test_leftover_placeholder_fails():
    task = DEV["dev-0001"].model_copy(update={"message": "Flight {CARRIER_XX}12"})
    with pytest.raises(PromptError, match=r"\{CARRIER_XX\}"):
        render_messages(RUNG0, task, IDENTITY)


def test_notice_text_is_caught(tmp_path):
    task = DEV["dev-0001"].model_copy(update={"message": "This says INVENTED FOR THIS PROJECT somewhere."})
    with pytest.raises(PromptError, match="notice text"):
        render_messages(RUNG0, task, IDENTITY)


def test_load_identity_errors(tmp_path, identity_file):
    assert load_identity(identity_file) == IDENTITY
    with pytest.raises(PromptError, match="not found"):
        load_identity(tmp_path / "missing.yaml")
    bad = tmp_path / "bad.yaml"
    bad.write_text(yaml.safe_dump({**IDENTITY, "AIRLINE": "  "}))
    with pytest.raises(PromptError, match="AIRLINE"):
        load_identity(bad)


def test_write_tools_lists_all_eight():
    text = render_write_tools()
    names = [line for line in text.splitlines() if line and not line.startswith(" ")]
    assert names == list(WRITE_TOOLS) and len(names) == 8
    assert '  - weight_kg: 10 | 20 | 32' in text
    assert '  - regime: "eu261" | "uk261"' in text
    assert '  - amount: number > 0 (at most 2 decimals, in the regime\'s currency: EUR for eu261, GBP for uk261)' in text
    assert '  - booking_ref: string or null (optional)' in text


def test_cli_prompt_show(identity_file, capsys):
    assert main(["prompt", "show", "rung0-dev", "dev-0001", "--identity", str(identity_file)]) == 0
    out = capsys.readouterr().out
    assert out.startswith("===== system =====") and IDENTITY["AIRLINE"] in out
    assert main(["prompt", "show", "rung0-dev", "dev-0001", "--identity", "/nonexistent.yaml"]) == 1


# --- config -----------------------------------------------------------------------------------------------

def test_example_configs_load():
    cfg = load_experiment("rung0-dev", ["model.sampling.temperature=1.0", "trials=1"])
    assert cfg.rung == 0 and cfg.split == "dev" and cfg.trials == 1 and cfg.model.sampling.temperature == 1.0
    assert cfg.model.base_url == "http://127.0.0.1:8080/v1"
    assert load_experiment("rung0-dev").trials == 3
    ollama = yaml.safe_load((REPO / "configs" / "models" / "local-ollama.yaml").read_text())
    assert ollama["base_url"] == "http://127.0.0.1:11434/v1"


def test_overrides_and_hash():
    base = experiment("http://x/v1")
    other = resolve({**base.model_dump(mode="json")}, ["model.sampling.min_p=0.05", "model.extra_body.a.b=true"])
    assert other.model.sampling.min_p == 0.05 and other.model.extra_body == {"a": {"b": True}}
    assert other.config_hash() != base.config_hash()
    assert resolve(base.model_dump(mode="json")).config_hash() == base.config_hash()


@pytest.mark.parametrize("override, error", [
    ("model.sampling.temp=1", "temp"), ("nonsense=1", "nonsense"), ("trials", "key=value"),
    ("prompt=configs/x.md", "under prompts/"), ("model.extra_body.top_k=5", "both sampling and extra_body"),
])
def test_bad_overrides(override, error):
    with pytest.raises(ConfigError, match=error):
        resolve(experiment("http://x/v1").model_dump(mode="json"), [override])


# --- client -----------------------------------------------------------------------------------------------

@pytest.mark.parametrize("content, answer, reasoning", [
    ("plain answer", "plain answer", None),
    ("<think>hmm</think>\n\nanswer", "answer", "hmm"),
    ("  <think>\na\n</think>answer", "answer", "a"),
    ("hmm, the opening tag was in the prompt</think>\nanswer", "answer", "hmm, the opening tag was in the prompt"),
    ("<think>cut off before the end", "", "cut off before the end"),
])
def test_split_reasoning(content, answer, reasoning):
    assert split_reasoning(content) == (answer, reasoning)


def test_request_params_split_sampling():
    cfg = experiment("http://x/v1", model={"name": "f", "base_url": "http://x/v1", "model": "m", "max_tokens": 9,
                                           "sampling": {"temperature": 0.6, "top_p": 0.95, "top_k": 20, "min_p": 0,
                                                        "repetition_penalty": 1.05, "presence_penalty": 1.5},
                                           "extra_body": {"chat_template_kwargs": {"enable_thinking": False}}})
    params = LLMClient(cfg.model).request_params([{"role": "user", "content": "hi"}])
    assert params["temperature"] == 0.6 and params["top_p"] == 0.95 and params["presence_penalty"] == 1.5
    assert params["extra_body"] == {"top_k": 20, "min_p": 0, "repetition_penalty": 1.05,
                                    "chat_template_kwargs": {"enable_thinking": False}}
    assert params["stream"] is True and params["stream_options"] == {"include_usage": True}
    assert params["max_tokens"] == 9


def test_connection_error_is_an_infra_error():
    cfg = experiment("http://127.0.0.1:9/v1")  # nothing listens on port 9
    record = LLMClient(cfg.model, backoff_s=(0, 0, 0)).chat([{"role": "user", "content": "hi"}])
    assert record.infra_error and record.attempts == 4 and record.answer is None


def test_broken_off_stream_is_an_infra_error(fake_server):
    """A stream without a finish_reason (the server crashed) is retried, and never graded."""
    cfg = experiment(fake_server.url)
    fake_server.script = {"crash": [{"text": "half a rep", "finish": None}],
                          "once": [{"text": "half a rep", "finish": None}, {"text": "whole reply"}]}
    record = fast_client(cfg.model).chat([{"role": "user", "content": "crash"}])
    assert "finish_reason" in record.infra_error and record.attempts == 4 and record.answer is None
    record = fast_client(cfg.model).chat([{"role": "user", "content": "once"}])
    assert record.infra_error is None and record.attempts == 2 and record.answer == "whole reply"


# --- metrics ----------------------------------------------------------------------------------------------

def rows_of(spec):
    """spec: {task_id: [True/False/None ...]} (None = infra error)."""
    return [{"task_id": t, "family": "f", "trial": i + 1, "resolution_correct": v, "card_valid": v is not None,
             "infra_error": "HTTP 500" if v is None else None}
            for t, vs in spec.items() for i, v in enumerate(vs)]


def test_pass_hat_k():
    stats = list(m.task_stats(rows_of({"a": [True, True, False]})).values())
    assert [m.pass_hat_k(stats, k)[0] for k in (1, 2, 3)] == pytest.approx([2 / 3, 1 / 3, 0])
    stats = list(m.task_stats(rows_of({"a": [True] * 3, "b": [False, True, True]})).values())
    assert m.pass_hat_k(stats, 3) == (0.5, 2, 0)


def test_infra_errors_are_left_out():
    rows = rows_of({"a": [True, None, True], "b": [False, False, False]})
    stats = list(m.task_stats(rows).values())
    assert m.success_rate(stats) == pytest.approx(2 / 5)
    assert m.pass_hat_k(stats, 3) == (0.0, 1, 1)  # a has only 2 graded trials
    assert m.pass_hat_k(stats, 2) == (0.5, 2, 0)
    assert len(m.infra_errors(rows)) == 1


def test_bootstrap_is_deterministic():
    stats = list(m.task_stats(rows_of({f"t{i}": [i % 2 == 0, i % 3 == 0, True] for i in range(12)})).values())
    a = m.bootstrap_ci(stats, m.success_rate, seed=0)
    assert a == m.bootstrap_ci(stats, m.success_rate, seed=0)
    assert a != m.bootstrap_ci(stats, m.success_rate, seed=1)
    lo, hi = a
    assert lo <= m.success_rate(stats) <= hi


def test_paired_bootstrap_identical_runs():
    stats = m.task_stats(rows_of({f"t{i}": [i % 2 == 0, True, i % 3 == 0] for i in range(10)}))
    for stat in (m.success_rate, m.pass3):
        res = m.paired_bootstrap(stats, stats, stat, seed=0)
        assert res["diff"] == 0 and res["ci"] == (0, 0) and res["excludes_zero"] is False


def test_paired_bootstrap_clear_difference():
    good = m.task_stats(rows_of({f"t{i}": [True] * 3 for i in range(20)}))
    bad = m.task_stats(rows_of({f"t{i}": [False] * 3 for i in range(20)}))
    res = m.paired_bootstrap(good, bad, m.success_rate, seed=0)
    assert res["diff"] == 1 and res["excludes_zero"] is True


def test_percentile_and_cost():
    assert m.percentile([1, 2, 3, 4], 50) == 2.5 and m.percentile([5], 95) == 5 and m.percentile([], 50) is None
    rows = [{"task_id": "a", "infra_error": None, "prompt_tokens": 1_000_000, "completion_tokens": 500_000},
            {"task_id": "a", "infra_error": None, "prompt_tokens": 1_000_000, "completion_tokens": 0},
            {"task_id": "b", "infra_error": None, "prompt_tokens": 0, "completion_tokens": 0}]
    assert m.eur_per_task(rows, 1.0, 2.0) == pytest.approx((1 + 1 + 1) / 2)
    assert m.eur_per_task(rows, 0, 0) == 0
    assert m.eur_per_task([{**rows[0], "prompt_tokens": None}], 1.0, 2.0) is None


def test_retrieved_sections_slot(tmp_path):
    tpl = tmp_path / "t.md"
    tpl.write_text("===system===\nFound:\n{{retrieved}}\n===user===\n{{message}}\n")
    system, _ = render_messages(tpl, DEV["dev-0001"], IDENTITY, retrieved="[law]\n{{message}} stays text")
    assert system["content"] == "Found:\n[law]\n{{message}} stays text"  # inserted text is never a slot
    with pytest.raises(PromptError, match="retrieved"):
        render_messages(tpl, DEV["dev-0001"], IDENTITY)


def test_retrieved_key_leaves_older_configs_unchanged():
    old = load_experiment("rung1-dev")
    assert "retrieved" not in old.model_dump(mode="json")
    assert resolve(old.model_dump(mode="json"), ["retrieved=dev-1.json"]).config_hash() != old.config_hash()
