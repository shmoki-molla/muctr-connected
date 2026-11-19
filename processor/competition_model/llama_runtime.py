"""Manage a local llama.cpp server: actual GPU offload, then CPU fallback."""
import json
import os
from pathlib import Path
import re
import secrets
import socket
import subprocess
import time
import urllib.error
import urllib.request


def windows_flags():
    return subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0


def available_gpu(server):
    try:
        result = subprocess.run([str(server), "--list-devices"], capture_output=True, text=True,
                                encoding="utf-8", errors="replace", timeout=30, creationflags=windows_flags())
        listing = result.stdout + result.stderr
        return result.returncode == 0 and bool(re.search(r"(?:Vulkan|CUDA|SYCL|Metal)\d+:", listing)), listing
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, type(exc).__name__


def offloaded_layers(log):
    matches = re.findall(r"offloaded\s+(\d+)/(\d+)\s+layers?\s+to\s+GPU", log, re.I)
    return max((int(count) for count, _ in matches), default=0)


def full_gpu_offload(log):
    matches = re.findall(r"offloaded\s+(\d+)/(\d+)\s+layers?\s+to\s+GPU", log, re.I)
    return any(int(count) == int(total) and int(total) > 0 for count, total in matches)


class LocalLlamaServer:
    def __init__(self, model, installation, logs, device="gpu", context=8192, reasoning_budget=None, low_memory=False):
        self.model = Path(model).resolve()
        self.installation = Path(installation).resolve()
        self.logs = Path(logs).resolve()
        self.device = device
        self.context = context
        self.reasoning_budget = reasoning_budget
        self.low_memory = low_memory
        self.process = None
        self.log_stream = None
        self.token = secrets.token_urlsafe(32)
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        self.attempts = []
        self.info = {}

    def request(self, path, data=None, timeout=180):
        request = urllib.request.Request(self.base + path,
            data=json.dumps(data, ensure_ascii=False).encode("utf-8") if data is not None else None,
            headers={"Authorization": "Bearer " + self.token, "Content-Type": "application/json"})
        with self.opener.open(request, timeout=timeout) as response:
            return json.load(response)

    def stop(self):
        if self.process is not None:
            if self.process.poll() is None:
                self.process.terminate()
                try:
                    self.process.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    self.process.kill()
                    self.process.wait(timeout=10)
            self.process = None
        if self.log_stream:
            self.log_stream.close()
            self.log_stream = None

    def __enter__(self):
        if self.device not in ("auto", "gpu", "cpu"):
            raise ValueError("Device must be auto, gpu or cpu")
        if not self.model.is_file():
            raise FileNotFoundError(self.model)
        manifest = json.loads(self.installation.read_text(encoding="utf-8-sig"))
        self.logs.mkdir(parents=True, exist_ok=True)
        backends = manifest["backends"]
        attempts = []
        gpu_device = None
        if self.device != "cpu":
            gpu = backends.get("vulkan", backends.get("cuda"))
            if gpu:
                present, listing = available_gpu(Path(gpu["server"]))
                (self.logs / "gpu-devices.txt").write_text(listing, encoding="utf-8")
                if present:
                    gpu_device = re.search(r"((?:Vulkan|CUDA|SYCL|Metal)\d+):", listing).group(1)
                    attempts.append(("gpu", gpu))
                else:
                    self.attempts.append({"device": "gpu", "error": "no_usable_gpu_backend"})
        if self.device != "gpu":
            attempts.append(("cpu", backends["cpu"]))
        for device, backend in attempts:
            server = Path(backend["server"])
            with socket.socket() as endpoint:
                endpoint.bind(("127.0.0.1", 0))
                port = endpoint.getsockname()[1]
            self.base = f"http://127.0.0.1:{port}"
            log_path = self.logs / f"llama-{device}.log"
            command = [str(server), "--model", str(self.model), "--host", "127.0.0.1", "--port", str(port),
                       "--ctx-size", str(self.context), "--parallel", "1", "--n-gpu-layers", "99" if device == "gpu" else "0",
                       "--threads", str(min(os.cpu_count() or 4, 8)), "--jinja", "--log-verbosity", "4"]
            if device == "gpu":
                command += ["--device", gpu_device]
            if self.low_memory:
                command += ["--cache-ram", "0", "--ctx-checkpoints", "0"]
            if self.reasoning_budget is not None:
                command += ["--reasoning-budget", str(self.reasoning_budget)]
            self.log_stream = log_path.open("wb")
            env = dict(os.environ, LLAMA_API_KEY=self.token)
            try:
                self.process = subprocess.Popen(command, stdout=self.log_stream, stderr=subprocess.STDOUT,
                                                env=env, creationflags=windows_flags())
                deadline = time.monotonic() + 120
                ready = False
                while time.monotonic() < deadline and self.process.poll() is None:
                    try:
                        ready = self.request("/health", timeout=2).get("status") == "ok"
                        if ready:
                            break
                    except (OSError, urllib.error.URLError, ValueError):
                        pass
                    time.sleep(0.2)
                if not ready:
                    raise RuntimeError("server_start_failed")
                self.log_stream.flush()
                log_text = log_path.read_text(encoding="utf-8", errors="replace")
                layers = offloaded_layers(log_text)
                if device == "gpu" and not layers:
                    raise RuntimeError("gpu_offload_not_confirmed")
                if self.device == "gpu" and not full_gpu_offload(log_text):
                    raise RuntimeError("full_gpu_offload_required")
                self.info = {"device": device, "backend": "vulkan" if device == "gpu" and "vulkan" in backends else device,
                             "offloaded_layers": layers, "release": manifest["release"], "context": self.context,
                             "gpu_device": gpu_device if device == "gpu" else None,
                             "reasoning_budget": self.reasoning_budget,
                             "server": str(server), "attempts": self.attempts}
                return self
            except (OSError, RuntimeError) as exc:
                self.attempts.append({"device": device, "error": str(exc), "log": str(log_path)})
                self.stop()
        raise RuntimeError("No working llama.cpp backend: " + json.dumps(self.attempts))

    def __exit__(self, *args):
        self.stop()

    def extract(self, messages, schema, max_tokens=1800, thinking=False, temperature=0, timeout=180, json_only=False):
        payload = {
            "messages": messages, "temperature": temperature, "seed": 20261113, "max_tokens": max_tokens,
            "chat_template_kwargs": {"enable_thinking": thinking},
            "response_format": {"type": "json_schema", "json_schema": {"name": "requirements", "strict": True, "schema": schema}},
        }
        if json_only:
            # Prompt-only JSON avoids expensive nested/recurrent grammar states.
            # The competition pipeline strictly parses and validates every rule.
            payload.pop("response_format")
        payload["stream"] = False
        (self.logs / "request-settings.json").write_text(json.dumps({"json_only": json_only,
            "response_format": payload.get("response_format"), "max_tokens": max_tokens}), encoding="utf-8")
        if thinking:
            payload.update(top_p=0.95, top_k=20, min_p=0)
        response = self.request("/v1/chat/completions", payload, timeout=timeout)
        choice = response["choices"][0]
        return choice["message"].get("content") or "", {"finish_reason": choice.get("finish_reason"),
                                              "reasoning_characters": len(choice["message"].get("reasoning_content") or ""),
                                              "usage": response.get("usage"), "timings": response.get("timings")}
