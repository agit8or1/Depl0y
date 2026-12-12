"""The LLM VM cloud-init: every engine installs, downloads and serves its model,
GPU drivers come from the vendors' signed repositories, and failures surface in
the setup status instead of being swallowed."""
import base64
import hashlib
import json
import re
import shutil
import subprocess

import pytest
import yaml

from app.api.llm import (
    LLM_CATALOG,
    _access_port,
    _hostpci_value,
    _parse_setup_status,
    validate_llm_selection,
)
from app.services.cloudinit import build_deploy_user_data
from app.services.llm_cloudinit import (
    AMDGPU_DRIVER_VERSION,
    GGUF_MODELS,
    LLAMA_CPP_ASSETS,
    LLAMA_CPP_RELEASE,
    LOCALAI_GALLERY_MODELS,
    LOCALAI_VERSION,
    NVIDIA_CTK_VERSION,
    OPEN_WEBUI_IMAGE,
    ROCM_KEY_FINGERPRINT,
    ROCM_VERSION,
    SETUP_STATUS_FILE,
    VLLM_MODELS,
    VLLM_VERSION,
    LLMCloudInitService,
    _PREAMBLE,
)

GPU_DEVICE = "0000:01:00.0"


def _deployable_combinations():
    for engine in LLM_CATALOG["engines"]:
        for model in LLM_CATALOG["models"][engine["id"]]:
            for gpu in ("none", "nvidia", "amd"):
                for ui in ("open-webui", "api-only", "comfyui"):
                    if validate_llm_selection(engine["id"], model["id"], ui, gpu != "none", gpu,
                                              GPU_DEVICE, "ubuntu2404") is None:
                        yield engine["id"], model["id"], gpu, ui


COMBOS = list(_deployable_combinations())


def _script(engine, model, gpu="none", ui="api-only"):
    return LLMCloudInitService.generate_setup_script(engine, model, ui, gpu != "none", gpu)


def _user_data(engine, model, gpu="none", ui="api-only"):
    cfg = LLMCloudInitService.generate_cloud_init_config(engine, model, ui, gpu != "none", gpu)
    return build_deploy_user_data("llm", "admin", "pw", None, cfg)


# ── Every deployable combination renders valid YAML and valid bash ──────────

def test_every_engine_and_gpu_vendor_has_a_deployable_combination():
    seen = {(e, g) for e, _, g, _ in COMBOS}
    for engine in LLM_CATALOG["engines"]:
        for gpu in engine["gpu_types"]:
            assert (engine["id"], gpu) in seen
        if engine["cpu_supported"]:
            assert (engine["id"], "none") in seen


@pytest.mark.skipif(shutil.which("bash") is None, reason="bash not installed")
@pytest.mark.parametrize("engine,model,gpu,ui", COMBOS)
def test_rendered_cloud_init_is_valid_yaml_and_bash(engine, model, gpu, ui, tmp_path):
    ud = _user_data(engine, model, gpu, ui)
    assert ud.startswith("#cloud-config\n")
    doc = yaml.safe_load(ud)
    setup = next(f for f in doc["write_files"] if f["path"] == "/opt/setup-llm.sh")
    script = base64.b64decode(setup["content"]).decode()
    path = tmp_path / "setup.sh"
    path.write_text(script)
    res = subprocess.run(["bash", "-n", str(path)], capture_output=True, text=True)
    assert res.returncode == 0, res.stderr
    for cmd in doc["runcmd"]:
        res = subprocess.run(["bash", "-n", "-c", cmd], capture_output=True, text=True)
        assert res.returncode == 0, (cmd, res.stderr)
    assert any("/opt/setup-llm.sh" in c for c in doc["runcmd"])
    # The script reports its outcome where the backend reads it.
    assert 'llm_status complete "Setup complete"' in script
    assert "|| true" not in script


# ── llama.cpp ───────────────────────────────────────────────────────────────

@pytest.mark.parametrize("model", [m["id"] for m in LLM_CATALOG["models"]["llama.cpp"]])
def test_llama_cpp_downloads_the_gguf_and_serves_it(model):
    s = _script("llama.cpp", model)
    src = GGUF_MODELS[model]
    # pinned release binary with its digest, not an unpinned git clone
    assert "git clone" not in s
    cpu = LLAMA_CPP_ASSETS["cpu"]
    assert f"/releases/download/{LLAMA_CPP_RELEASE}/{cpu['file']}" in s
    assert cpu["sha256"] in s
    # the selected model's GGUF, pinned to a commit and checksum-verified
    url = f"https://huggingface.co/{src['repo']}/resolve/{src['revision']}/{src['file']}"
    assert f"download_verified {url} /var/lib/llama/models/{src['file']} {src['sha256']}" in s
    # a hardened unit run by a dedicated user, enabled, started and health-checked
    assert "cat > /etc/systemd/system/llama-server.service" in s
    assert "useradd --system --user-group --home-dir /var/lib/llama" in s
    for directive in ("User=llama", "NoNewPrivileges=yes", "ProtectSystem=strict",
                      "ProtectHome=yes", "PrivateTmp=yes", "PrivateDevices=yes"):
        assert directive in s
    assert f"--model /var/lib/llama/models/{src['file']}" in s
    assert f"--alias {model}" in s
    assert "--host 0.0.0.0 --port 8080" in s
    assert "--ctx-size 4096" in s
    assert "--n-gpu-layers 0" in s
    assert "systemctl enable llama-server" in s
    assert "systemctl restart llama-server" in s
    assert "wait_http http://127.0.0.1:8080/health" in s
    assert f"smoke_test_chat http://127.0.0.1:8080 {model}" in s


def test_llama_cpp_gpu_builds_offload_layers():
    nv = _script("llama.cpp", "mistral-7b-instruct", "nvidia")
    assert LLAMA_CPP_ASSETS["cuda"]["sha256"] in nv and LLAMA_CPP_ASSETS["cudart"]["sha256"] in nv
    assert "--n-gpu-layers all" in nv
    assert "PrivateDevices=yes" not in nv  # needs /dev/nvidia*
    assert "ExecStartPre=+/usr/local/sbin/depl0y-nvidia-devices" in nv
    amd = _script("llama.cpp", "mistral-7b-instruct", "amd")
    assert LLAMA_CPP_ASSETS["rocm"]["sha256"] in amd
    assert "--n-gpu-layers all" in amd
    assert "SupplementaryGroups=render video" in amd
    # the HIP binary links the ROCm runtime + hipBLAS/rocBLAS
    assert "apt-get install -y rocminfo rocm-hip-runtime hipblas rocblas" in amd


# ── LocalAI ─────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("model", [m["id"] for m in LLM_CATALOG["models"]["localai"]])
def test_localai_loads_the_selected_model_from_a_pinned_image(model):
    s = _script("localai", model)
    gallery = LOCALAI_GALLERY_MODELS[model]
    assert "latest" not in s.split("# ── LocalAI")[1]
    assert f"docker pull localai/localai:{LOCALAI_VERSION}\n" in s
    assert f"localai/localai:{LOCALAI_VERSION} run --models-path /models {gallery}" in s
    assert "systemctl enable localai" in s
    assert f'until localai_has_model "{gallery}"' in s
    assert f'smoke_test_chat http://127.0.0.1:8080 "{gallery}"' in s


def test_localai_gpu_variants():
    nv = _script("localai", "llama3.2:1b", "nvidia")
    assert f"localai/localai:{LOCALAI_VERSION}-gpu-nvidia-cuda-12" in nv
    assert "--gpus all" in nv
    # --gpus needs the NVIDIA Container Toolkit, pinned and from NVIDIA's signed repo
    assert f"nvidia-container-toolkit={NVIDIA_CTK_VERSION}" in nv
    assert "nvidia-ctk runtime configure --runtime=docker" in nv
    amd = _script("localai", "llama3.2:1b", "amd")
    assert f"localai/localai:{LOCALAI_VERSION}-gpu-hipblas" in amd
    assert "--device=/dev/kfd --device=/dev/dri" in amd


# ── vLLM ────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("model", [m["id"] for m in LLM_CATALOG["models"]["vllm"]])
def test_vllm_pins_version_and_model_revision(model):
    s = _script("vllm", model, "nvidia")
    src = VLLM_MODELS[model]
    assert f'pip install "vllm=={VLLM_VERSION}"' in s
    assert f"vllm serve {src['repo']}" in s
    assert f"--revision {src['revision']}" in s
    assert f"--served-model-name {src['served_name']}" in s
    assert "User=vllm" in s and "User=root" not in s
    assert "wait_http http://127.0.0.1:8000/health" in s
    assert "sys.version_info >= (3, 11)" in s


def test_vllm_without_nvidia_is_refused():
    with pytest.raises(ValueError):
        _script("vllm", "mistral:7b", "none")
    with pytest.raises(ValueError):
        _script("vllm", "mistral:7b", "amd")


# ── GPU drivers ─────────────────────────────────────────────────────────────

@pytest.mark.parametrize("engine,model", [("ollama", "llama3.2:1b"), ("llama.cpp", "mistral-7b-instruct"),
                                          ("localai", "llama3.2:3b"), ("stable-diffusion", "sd-v1.5")])
def test_amd_installs_rocm_from_amds_signed_repository(engine, model):
    s = _script(engine, model, "amd")
    assert f"apt_key_verified https://repo.radeon.com/rocm/rocm.gpg.key {ROCM_KEY_FINGERPRINT} " \
           "/etc/apt/keyrings/rocm.gpg" in s
    assert (f"deb [arch=amd64 signed-by=/etc/apt/keyrings/rocm.gpg] https://repo.radeon.com/rocm/apt/"
            f"{ROCM_VERSION} $VERSION_CODENAME main") in s
    assert (f"https://repo.radeon.com/amdgpu/{AMDGPU_DRIVER_VERSION}/ubuntu $VERSION_CODENAME main") in s
    assert "Pin: release o=repo.radeon.com" in s
    assert "apt-get install -y amdgpu-dkms" in s
    # unsupported releases and invisible GPUs fail loudly instead of silently
    assert 'jammy|noble) ;;' in s
    assert "No AMD GPU is visible inside the VM" in s
    assert "rocm-hip-sdk || true" not in s
    for line in s.splitlines():
        if re.search(r"apt-get install|ubuntu-drivers|amdgpu|rocm", line):
            assert "|| true" not in line, line


def test_nvidia_driver_install_is_not_swallowed():
    s = _script("ollama", "llama3.2:1b", "nvidia")
    assert "ubuntu-drivers install\n" in s
    assert "|| true" not in s
    assert "No NVIDIA GPU is visible inside the VM" in s


@pytest.mark.parametrize("gpu", ["nvidia", "amd"])
def test_gpu_driver_reboot_resumes_setup(gpu):
    s = _script("llama.cpp", "mistral-7b-instruct", gpu)
    # if the freshly installed driver needs a reboot, setup resumes afterwards ...
    assert "depl0y-llm-setup-resume.service" in s
    assert "ConditionPathExists=/var/lib/depl0y-llm/resume-after-reboot" in s
    assert 'llm_status rebooting' in s
    # ... and a GPU that still does not work after the reboot is a reported failure
    assert 'if [ "$RESUMED" = 1 ]; then\n    llm_fail' in s
    # the driver stage comes before the engine
    assert s.index('llm_stage gpu-driver') < s.index('llm_stage engine-install')


def test_cpu_only_has_no_driver_stage():
    s = _script("llama.cpp", "mistral-7b-instruct")
    assert "gpu-driver" not in s and "repo.radeon.com" not in s and "ubuntu-drivers" not in s


# ── Open WebUI wiring ───────────────────────────────────────────────────────

@pytest.mark.parametrize("engine,model,gpu,port", [
    ("llama.cpp", "mistral-7b-instruct", "none", 8080),
    ("localai", "llama3.2:1b", "none", 8080),
    ("vllm", "qwen2.5:7b", "nvidia", 8000),
])
def test_open_webui_points_at_the_openai_compatible_engine(engine, model, gpu, port):
    s = _script(engine, model, gpu, "open-webui")
    assert f"-e OPENAI_API_BASE_URL=http://127.0.0.1:{port}/v1" in s
    assert "-e ENABLE_OLLAMA_API=false" in s
    assert "OLLAMA_BASE_URL" not in s
    assert OPEN_WEBUI_IMAGE in s and ":main" not in s


def test_ollama_api_listens_on_all_interfaces():
    s = _script("ollama", "llama3.2:1b")
    conf = s.split("override.conf << 'OLLAMA_CONF_EOF'")[1].split("OLLAMA_CONF_EOF")[0]
    assert 'Environment="OLLAMA_HOST=0.0.0.0:11434"' in conf
    # the installer has already started Ollama, so it must be restarted for the override to apply
    assert s.index("OLLAMA_HOST=0.0.0.0") < s.index("systemctl restart ollama")
    assert "systemctl start ollama" not in s


def test_open_webui_with_ollama_keeps_the_ollama_backend():
    s = _script("ollama", "llama3.2:1b", "none", "open-webui")
    assert "-e OLLAMA_BASE_URL=http://127.0.0.1:11434" in s
    assert "OPENAI_API_BASE_URL" not in s


# ── Catalogue ↔ generator consistency and selection rules ───────────────────

def test_every_catalogue_model_has_a_download_source():
    assert {m["id"] for m in LLM_CATALOG["models"]["llama.cpp"]} <= set(GGUF_MODELS)
    assert {m["id"] for m in LLM_CATALOG["models"]["localai"]} <= set(LOCALAI_GALLERY_MODELS)
    assert {m["id"] for m in LLM_CATALOG["models"]["vllm"]} <= set(VLLM_MODELS)
    for src in GGUF_MODELS.values():
        assert re.fullmatch(r"[0-9a-f]{64}", src["sha256"])
        assert re.fullmatch(r"[0-9a-f]{40}", src["revision"])
        assert src["file"].endswith(".gguf")
    for m in LLM_CATALOG["models"]["llama.cpp"]:
        assert m["source"].startswith("huggingface.co/")


@pytest.mark.parametrize("args,ok", [
    (("llama.cpp", "mistral-7b-instruct", "open-webui", False, None, None, "ubuntu2204"), True),
    (("llama.cpp", "llama3.1:8b", "api-only", False, None, None, "ubuntu2404"), False),  # not a GGUF entry
    (("vllm", "llama3.1:8b", "api-only", False, None, None, "ubuntu2404"), False),  # vLLM needs a GPU
    (("vllm", "llama3.1:8b", "api-only", True, "amd", GPU_DEVICE, "ubuntu2404"), False),  # NVIDIA only
    (("vllm", "llama3.1:8b", "api-only", True, "nvidia", GPU_DEVICE, "ubuntu2204"), False),  # Python 3.10
    (("vllm", "llama3.1:8b", "api-only", True, "nvidia", GPU_DEVICE, "ubuntu2404"), True),
    (("vllm", "mistral-7b-instruct", "api-only", True, "nvidia", GPU_DEVICE, "ubuntu2404"), False),
    (("localai", "llama3.2:1b", "api-only", True, "amd", None, "ubuntu2404"), False),  # no PCI device
    (("localai", "llama3.2:1b", "api-only", True, "intel", GPU_DEVICE, "ubuntu2404"), False),
    (("ollama", "llama3.2:1b", "comfyui", False, None, None, "ubuntu2404"), False),
    (("stable-diffusion", "sd-v1.5", "open-webui", False, None, None, "ubuntu2404"), False),
    (("stable-diffusion", "sd-v1.5", "comfyui", True, "amd", GPU_DEVICE, "ubuntu2404"), True),
])
def test_validate_llm_selection(args, ok):
    assert (validate_llm_selection(*args) is None) is ok


def test_access_ports_match_what_the_engines_listen_on():
    assert _access_port("llama.cpp", "api-only") == 8080
    assert _access_port("localai", "api-only") == 8080
    assert _access_port("vllm", "api-only") == 8000
    assert _access_port("ollama", "api-only") == 11434
    assert _access_port("llama.cpp", "open-webui") == 3000


def test_hostpci_passes_all_functions_without_x_vga():
    assert _hostpci_value("0000:01:00.0") == "0000:01:00,pcie=1"
    assert _hostpci_value("0000:03:00.1") == "0000:03:00.1,pcie=1"
    assert "x-vga" not in _hostpci_value("0000:01:00.0")


def test_gpu_is_attached_before_the_first_start(monkeypatch):
    """deploy_linux_vm hands the passthrough config to the deploy itself."""
    from app.services.deployment import DeploymentService
    svc = DeploymentService(db=None)
    seen = {}

    def fake_deploy(vm_id, extra_vm_config=None):
        seen["vm_id"], seen["extra"] = vm_id, extra_vm_config
        return True

    monkeypatch.setattr(svc, "_deploy_linux_vm", fake_deploy)
    assert svc.deploy_linux_vm(7, extra_vm_config={"hostpci0": "0000:01:00,pcie=1"})
    assert seen == {"vm_id": 7, "extra": {"hostpci0": "0000:01:00,pcie=1"}}


# ── Setup status reporting ──────────────────────────────────────────────────

def test_parse_setup_status():
    raw = {"content": json.dumps({"state": "failed", "stage": "gpu-driver", "message": "boom",
                                  "warnings": ["w1"], "updated": "2026-11-30T00:00:00Z"})}
    st = _parse_setup_status(raw)
    assert st["available"] and st["state"] == "failed" and st["stage"] == "gpu-driver"
    assert st["message"] == "boom" and st["warnings"] == ["w1"]
    assert _parse_setup_status({"content": "not json"})["available"] is False
    assert _parse_setup_status({"content": json.dumps({"state": "weird"})})["state"] == "unknown"
    assert SETUP_STATUS_FILE == "/var/lib/depl0y-llm/status.json"


def _helpers():
    """The status/download helper functions from the script preamble."""
    start = _PREAMBLE.index("llm_status() {")
    end = _PREAMBLE.index("# Wait for the dpkg lock")
    return _PREAMBLE[start:end]


def _run_helpers(tmp_path, body):
    status = tmp_path / "status.json"
    script = (f"set -eE\nSTATUS_FILE={status}\nLLM_STAGE=init\nLLM_WARNINGS=\"\"\n"
              + _helpers() + "\n" + body + "\n")
    path = tmp_path / "t.sh"
    path.write_text(script)
    res = subprocess.run(["bash", str(path)], capture_output=True, text=True, timeout=60)
    data = json.loads(status.read_text()) if status.exists() else None
    return res, data


needs_tools = pytest.mark.skipif(
    not (shutil.which("bash") and shutil.which("python3") and shutil.which("curl") and shutil.which("sha256sum")),
    reason="bash, python3, curl and sha256sum are needed")


@needs_tools
def test_a_failing_step_is_reported_as_failed(tmp_path):
    res, data = _run_helpers(tmp_path, 'llm_stage gpu-driver "Installing"\nllm_warn "w"\nfalse\necho unreachable')
    assert res.returncode != 0 and "unreachable" not in res.stdout
    assert data["state"] == "failed" and data["stage"] == "gpu-driver"
    assert "false" in data["message"] and data["warnings"] == ["w"]


@needs_tools
def test_llm_fail_and_complete_are_reported(tmp_path):
    res, data = _run_helpers(tmp_path, 'llm_stage engine-start "x"\nllm_fail "llama-server did not start"')
    assert res.returncode == 1 and data["state"] == "failed"
    assert data["message"] == "llama-server did not start"
    res, data = _run_helpers(tmp_path, 'LLM_STAGE=complete\nllm_status complete "Setup complete"')
    assert res.returncode == 0 and data["state"] == "complete"


@needs_tools
def test_download_verified_rejects_a_wrong_checksum(tmp_path):
    src = tmp_path / "model.gguf"
    src.write_bytes(b"gguf-bytes")
    good = hashlib.sha256(b"gguf-bytes").hexdigest()
    dest = tmp_path / "out.gguf"
    res, data = _run_helpers(tmp_path, f"download_verified file://{src} {dest} {good}")
    assert res.returncode == 0, res.stdout + res.stderr
    assert dest.read_bytes() == b"gguf-bytes"
    dest2 = tmp_path / "bad.gguf"
    res, data = _run_helpers(tmp_path, f"download_verified file://{src} {dest2} {'0' * 64}")
    assert res.returncode != 0 and not dest2.exists()
    assert data["state"] == "failed" and "SHA-256 mismatch" in data["message"]


# ── 2026-12 refresh: pinned installers and checksummed checkpoints ──────────

def test_ollama_install_is_pinned_and_from_ollama_com():
    from app.services.llm_cloudinit import OLLAMA_VERSION
    for engine, model in (("ollama", "llama3.2:1b"), ("meme-maker", "meme-maker-v1")):
        s = _script(engine, model)
        assert f"curl -fsSL https://ollama.com/install.sh | OLLAMA_VERSION={OLLAMA_VERSION} sh" in s
        assert "ollama.ai/install.sh" not in s


@pytest.mark.parametrize("engine,model", [("stable-diffusion", "sd-v1.5"), ("stable-diffusion", "sdxl"),
                                          ("meme-maker", "meme-maker-v1")])
def test_comfyui_clone_is_pinned_to_a_release(engine, model):
    from app.services.llm_cloudinit import COMFYUI_REF
    s = _script(engine, model)
    assert f"git clone --depth 1 --branch {COMFYUI_REF} https://github.com/Comfy-Org/ComfyUI /opt/comfyui" in s
    assert "comfyanonymous" not in s


@pytest.mark.parametrize("engine,model,key", [("stable-diffusion", "sd-v1.5", "sd-v1.5"),
                                              ("stable-diffusion", "dreamshaper-8", "dreamshaper-8"),
                                              ("stable-diffusion", "sdxl", "sdxl"),
                                              ("meme-maker", "meme-maker-v1", "dreamshaper-8")])
def test_sd_checkpoints_are_pinned_and_verified(engine, model, key):
    from app.services.llm_cloudinit import SD_CHECKPOINTS, sd_checkpoint_url
    c = SD_CHECKPOINTS[key]
    s = _script(engine, model)
    assert re.fullmatch(r"[0-9a-f]{64}", c["sha256"]) and re.fullmatch(r"[0-9a-f]{40}", c["revision"])
    assert (f"download_verified {sd_checkpoint_url(key)} /opt/comfyui/models/checkpoints/{c['file']} "
            f"{c['sha256']}") in s
    assert "/resolve/main/" not in s and "runwayml" not in s


def test_every_catalogue_model_has_a_pinned_source():
    from app.services.llm_cloudinit import VLLM_MODELS
    for m in LLM_CATALOG["models"]["llama.cpp"]:
        src = GGUF_MODELS[m["id"]]
        assert re.fullmatch(r"[0-9a-f]{40}", src["revision"]) and re.fullmatch(r"[0-9a-f]{64}", src["sha256"])
    for m in LLM_CATALOG["models"]["vllm"]:
        assert re.fullmatch(r"[0-9a-f]{40}", VLLM_MODELS[m["id"]]["revision"])
