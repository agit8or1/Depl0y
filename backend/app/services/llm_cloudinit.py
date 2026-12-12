"""LLM cloud-init configuration generator"""
import base64
import json
import logging
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Pinned upstream artefacts
#
# Everything the setup script downloads is pinned to a release and, where the
# upstream publishes one, verified against a SHA-256 digest or a signing-key
# fingerprint, so a deployment is reproducible and a tampered or moved file
# fails loudly instead of installing something unexpected.
# ---------------------------------------------------------------------------

# llama.cpp prebuilt release binaries (ggml-org/llama.cpp, build b12977 of
# 2026-12-04, the build behind the stable v1.1.1 release; stable releases carry no
# binaries, so the build tag is pinned). Digests are the ones the GitHub release
# API publishes per asset.
LLAMA_CPP_RELEASE = "b12977"
LLAMA_CPP_DOWNLOAD_BASE = (
    f"https://github.com/ggml-org/llama.cpp/releases/download/{LLAMA_CPP_RELEASE}"
)
LLAMA_CPP_ASSETS: Dict[str, Dict[str, str]] = {
    # CPU build: bundles every x86-64 CPU backend variant, picks one at runtime.
    "cpu": {
        "file": f"llama-{LLAMA_CPP_RELEASE}-bin-ubuntu-x64.tar.gz",
        "sha256": "59087e9af2e630a53bc41949c297b69a34d8c2b5aa6b60e1aa1fe11804d0a76b",
    },
    # CUDA 12.8 build; needs only the NVIDIA kernel driver plus the cudart
    # bundle below (cudart/cuBLAS), not a CUDA toolkit.
    "cuda": {
        "file": f"llama-{LLAMA_CPP_RELEASE}-bin-ubuntu-cuda-12.8-x64.tar.gz",
        "sha256": "894a5a682bf6dd95782b2f3225da8eb042ec99dc1d934b0d6d8ac1088a2b9ef9",
    },
    "cudart": {
        "file": f"cudart-llama-{LLAMA_CPP_RELEASE}-bin-ubuntu-cuda-12.8-x64.tar.gz",
        "sha256": "55bdcd57443b431f9397a7256dc9d292ceb9b001e452405be0d72662bc948964",
    },
    # HIP build. NOTE: upstream builds it against ROCm 10.0 (the asset name says so),
    # while the AMD GPU step installs ROCm 7.2.4; this mismatch predates this pin and
    # is unverified on AMD hardware. Moving AMD to ROCm 10.x is a separate change.
    "rocm": {
        "file": f"llama-{LLAMA_CPP_RELEASE}-bin-ubuntu-rocm-10.0-x64.tar.gz",
        "sha256": "5ceb725790715a57e3dce0f4098bb46e8794fcc7cebb1d8af828d033d6a5f911",
    },
}

# GGUF files for the llama.cpp catalogue (keyed by catalogue model id). The
# revision pins the Hugging Face commit; sha256 is the LFS object digest.
GGUF_MODELS: Dict[str, Dict[str, Any]] = {
    "llama-3.1-8b-instruct": {
        "repo": "MaziyarPanahi/Meta-Llama-3.1-8B-Instruct-GGUF",
        "revision": "1f301d86d760b435a11a56de3863bc0121bfb98f",
        "file": "Meta-Llama-3.1-8B-Instruct.Q4_K_M.gguf",
        "sha256": "c2f17f44af962660d1ad4cb1af91a731f219f3b326c2b14441f9df1f347f2815",
        "size_bytes": 4920734624,
    },
    "mistral-7b-instruct": {
        "repo": "MaziyarPanahi/Mistral-7B-Instruct-v0.3-GGUF",
        "revision": "ce89f595755a4bf2e2e05d155cc43cb847c78978",
        "file": "Mistral-7B-Instruct-v0.3.Q4_K_M.gguf",
        "sha256": "14850c84ff9f06e9b51d505d64815d5cc0cea0257380353ac0b3d21b21f6e024",
        "size_bytes": 4372811936,
    },
    # Added 2026-12-12 (Apache-2.0, ungated; revision and sha256 from the HF API).
    "qwen3-4b": {
        "repo": "Qwen/Qwen3-4B-GGUF",
        "revision": "bc640142c66e1fdd12af0bd68f40445458f3869b",
        "file": "Qwen3-4B-Q4_K_M.gguf",
        "sha256": "7485fe6f11af29433bc51cab58009521f205840f5b4ae3a32fa7f92e8534fdf5",
        "size_bytes": 2497280256,
    },
    "qwen3-8b": {
        "repo": "Qwen/Qwen3-8B-GGUF",
        "revision": "7c41481f57cb95916b40956ab2f0b139b296d974",
        "file": "Qwen3-8B-Q4_K_M.gguf",
        "sha256": "d98cdcbd03e17ce47681435b5150e34c1417f50b5c0019dd560e4882c5745785",
        "size_bytes": 5027783488,
    },
    "gpt-oss-20b": {
        "repo": "ggml-org/gpt-oss-20b-GGUF",
        "revision": "41e8a94d15d62070b36cf4553a0250717ecf46b8",
        "file": "gpt-oss-20b-MXFP4.gguf",
        "sha256": "27cd6c432c7672cb812a92f611cf3ba7bbc35928262bb1e1253ff4ee6ae35901",
        "size_bytes": 12109566624,
    },
}

# LocalAI: pinned image tag; the model is installed from LocalAI's model
# gallery by passing its gallery name to `local-ai run` (the gallery entries
# carry their own SHA-256 digests, which LocalAI verifies on download).
LOCALAI_VERSION = "v4.12.1"
LOCALAI_IMAGES: Dict[str, str] = {
    "cpu": f"localai/localai:{LOCALAI_VERSION}",
    "nvidia": f"localai/localai:{LOCALAI_VERSION}-gpu-nvidia-cuda-12",
    "amd": f"localai/localai:{LOCALAI_VERSION}-gpu-hipblas",
}
LOCALAI_GALLERY_MODELS: Dict[str, str] = {
    "llama3.2:1b": "llama-3.2-1b-instruct:q4_k_m",
    "llama3.2:3b": "llama-3.2-3b-instruct:q4_k_m",
    "llama3.1:8b": "meta-llama-3.1-8b-instruct",
    "mistral:7b": "mistral-7b-instruct-v0.3",
    "codellama:7b": "codellama-7b",
    "deepseek-r1:7b": "deepseek-r1-distill-qwen-7b",
}

# vLLM: pinned wheel; models pinned to a Hugging Face commit. Meta's own Llama
# repositories are gated (they need an accepted licence and an HF token), so
# the byte-identical, ungated unsloth mirrors are used and served under the
# upstream model name.
VLLM_VERSION = "0.33.0"
VLLM_MAX_MODEL_LEN = 8192
VLLM_MODELS: Dict[str, Dict[str, str]] = {
    "llama3.1:8b": {
        "repo": "unsloth/Llama-3.1-8B-Instruct",
        "revision": "4699cc75b550f9c6f3173fb80f4703b62d946aa5",
        "served_name": "meta-llama/Llama-3.1-8B-Instruct",
    },
    "llama3.1:70b": {
        "repo": "unsloth/Meta-Llama-3.1-70B-Instruct",
        "revision": "1fdd0a465a29664d155aee8a9f77c55a65cc8d5f",
        "served_name": "meta-llama/Llama-3.1-70B-Instruct",
    },
    "mistral:7b": {
        "repo": "mistralai/Mistral-7B-Instruct-v0.3",
        "revision": "c170c708c41dac9275d15a8fff4eca08d52bab71",
        "served_name": "mistralai/Mistral-7B-Instruct-v0.3",
    },
    "qwen2.5:7b": {
        "repo": "Qwen/Qwen2.5-7B-Instruct",
        "revision": "a09a35458c702b33eeacc393d103063234e8bc28",
        "served_name": "Qwen/Qwen2.5-7B-Instruct",
    },
    # Added 2026-12-12: ungated Apache-2.0 repositories, revisions from the HF API.
    "qwen3:4b": {
        "repo": "Qwen/Qwen3-4B-Instruct-2507",
        "revision": "cdbee75f17c01a7cc42f958dc650907174af0554",
        "served_name": "Qwen/Qwen3-4B-Instruct-2507",
    },
    "qwen3:8b": {
        "repo": "Qwen/Qwen3-8B",
        "revision": "b968826d9c46dd6066d109eabc6255188de91218",
        "served_name": "Qwen/Qwen3-8B",
    },
    "ministral-3:8b": {
        "repo": "mistralai/Ministral-3-8B-Instruct-2512",
        "revision": "d2ff65a33fc5f72d77a65a2bc366feefd44ca320",
        "served_name": "mistralai/Ministral-3-8B-Instruct-2512",
    },
    "gpt-oss:20b": {
        "repo": "openai/gpt-oss-20b",
        "revision": "6cee5e81ee83917806bbde320786a8fb61efebee",
        "served_name": "openai/gpt-oss-20b",
    },
}

# AMD ROCm, installed the way AMD documents for Ubuntu: AMD's apt repositories
# signed by the ROCm key (fingerprint checked before it is trusted), with the
# amdgpu kernel driver release that pairs with this ROCm release.
ROCM_VERSION = "7.2.4"
AMDGPU_DRIVER_VERSION = "30.30.4"
ROCM_KEY_URL = "https://repo.radeon.com/rocm/rocm.gpg.key"
ROCM_KEY_FINGERPRINT = "CA8BB4727A47B4D09B4EE8969386B48A1A693C5C"
ROCM_UBUNTU_CODENAMES = ("jammy", "noble")

# NVIDIA Container Toolkit (needed for `docker run --gpus` with LocalAI).
NVIDIA_CTK_VERSION = "1.20.2-1"
NVIDIA_CTK_REPO = "https://nvidia.github.io/libnvidia-container"
NVIDIA_CTK_KEY_FINGERPRINT = "C95B321B61E88C1809C4F759DDCAE044F796ECB0"

# v0.14.0 (2026-12-07). No published advisory affects v0.13.1 either; this follows the
# release line. Expect a database migration on first start.
OPEN_WEBUI_IMAGE = "ghcr.io/open-webui/open-webui:v0.14.0"

# PyTorch wheel indexes for the ComfyUI-based engines. cu121 stopped at torch 2.5.1;
# cu126 (torch 2.14.x) keeps working with older NVIDIA drivers, and rocm7.2 matches
# the ROCm 7.2.x runtime installed above.
TORCH_INDEX_NVIDIA = "https://download.pytorch.org/whl/cu126"
TORCH_INDEX_AMD = "https://download.pytorch.org/whl/rocm7.2"
TORCH_INDEX_CPU = "https://download.pytorch.org/whl/cpu"

# Ollama: official install script, pinned to a release (the script downloads
# ollama-linux-<arch>.tar.zst for ?version=<OLLAMA_VERSION>). The script itself does no
# checksum check; it comes over HTTPS from ollama.com.
OLLAMA_VERSION = "0.40.22"
OLLAMA_INSTALL = f"curl -fsSL https://ollama.com/install.sh | OLLAMA_VERSION={OLLAMA_VERSION} sh"

# ComfyUI moved from comfyanonymous/ComfyUI to Comfy-Org/ComfyUI; clone a release tag.
COMFYUI_REPO = "https://github.com/Comfy-Org/ComfyUI"
COMFYUI_REF = "v0.48.2"
COMFYUI_CLONE = f"git clone --depth 1 --branch {COMFYUI_REF} {COMFYUI_REPO} /opt/comfyui"

# Stable Diffusion checkpoints, pinned to a Hugging Face commit and verified by
# SHA-256 (runwayml/stable-diffusion-v1-5 was removed; its successor repo is used).
SD_CHECKPOINTS: Dict[str, Dict[str, Any]] = {
    "sd-v1.5": {
        "repo": "stable-diffusion-v1-5/stable-diffusion-v1-5",
        "revision": "451f4fe16113bff5a5d2269ed5ad43b0592e9a14",
        "file": "v1-5-pruned-emaonly.safetensors",
        "sha256": "6ce0161689b3853acaa03779ec93eafe75a02f4ced659bee03f50797806fa2fa",
        "size_bytes": 4265146304,
    },
    "dreamshaper-8": {
        "repo": "Lykon/DreamShaper",
        "revision": "228d79cb20811466f5c5710aa91f05dabd0b8a14",
        "file": "DreamShaper_8_pruned.safetensors",
        "sha256": "879db523c30d3b9017143d56705015e15a2cb5628762c11d086fed9538abd7fd",
        "size_bytes": 2132625894,
    },
    "sdxl": {
        "repo": "stabilityai/stable-diffusion-xl-base-1.0",
        "revision": "462165984030d82259a11f4367a4eed129e94a7b",
        "file": "sd_xl_base_1.0.safetensors",
        "sha256": "31e35c80fc4829d14f90153f4c74cd59c90b779f6afe05a74cd6120b893f7e5b",
        "size_bytes": 6938078334,
    },
}


def sd_checkpoint_url(model: str) -> str:
    c = SD_CHECKPOINTS[model]
    return f"https://huggingface.co/{c['repo']}/resolve/{c['revision']}/{c['file']}"


# Run as root (ExecStartPre=+) before sandboxed CUDA services start.
NVIDIA_DEVICES_HELPER = "/usr/local/sbin/depl0y-nvidia-devices"

# Where the setup script reports progress; read back through the guest agent.
SETUP_STATUS_FILE = "/var/lib/depl0y-llm/status.json"

# API port each text engine serves on inside the VM.
ENGINE_API_PORTS: Dict[str, int] = {
    "ollama": 11434,
    "llama.cpp": 8080,
    "localai": 8080,
    "vllm": 8000,
}


def engine_api_port(engine: str) -> Optional[int]:
    """Return the API port an engine listens on, or None for image engines."""
    return ENGINE_API_PORTS.get(engine)


# ---------------------------------------------------------------------------
# Shell building blocks
# ---------------------------------------------------------------------------

_PREAMBLE = r'''#!/bin/bash
# Generated by Depl0y. Installs the LLM engine and model in the background.
# Safe to re-run: it resumes here after the GPU-driver reboot.
set -eE
exec >> /var/log/llm-setup.log 2>&1

# Ensure HOME is set — cloud-init runs without a login shell
export HOME=/root
export USER=root
export DEBIAN_FRONTEND=noninteractive

STATUS_DIR=/var/lib/depl0y-llm
STATUS_FILE=$STATUS_DIR/status.json
RESUME_MARKER=$STATUS_DIR/resume-after-reboot
mkdir -p "$STATUS_DIR"
chmod 0755 "$STATUS_DIR"
LLM_STAGE=init
LLM_WARNINGS=""

# Progress/status reporting: Depl0y reads $STATUS_FILE through the guest agent.
llm_status() {  # <state> <message>
  python3 - "$1" "$LLM_STAGE" "$2" "$LLM_WARNINGS" "$STATUS_FILE" <<'STATUS_PY'
import datetime, json, os, sys
state, stage, message, warnings, path = sys.argv[1:6]
data = {
    "state": state,
    "stage": stage,
    "message": message,
    "warnings": [w for w in warnings.split("\n") if w],
    "updated": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
}
tmp = path + ".tmp"
with open(tmp, "w") as fh:
    json.dump(data, fh)
os.chmod(tmp, 0o644)
os.replace(tmp, path)
STATUS_PY
}
llm_stage() {  # <stage-id> <message>
  LLM_STAGE="$1"
  echo "=== [$1] $2 ($(date)) ==="
  llm_status running "$2"
}
llm_warn() {
  echo "WARNING: $1"
  LLM_WARNINGS="${LLM_WARNINGS}$1"$'\n'
}
llm_fail() {
  echo "ERROR: $1"
  trap - ERR
  llm_status failed "$1"
  exit 1
}
trap 'rc=$?; trap - ERR; echo "ERROR: stage $LLM_STAGE failed (exit $rc) at line $LINENO: $BASH_COMMAND"; llm_status failed "Stage $LLM_STAGE failed (exit $rc): $BASH_COMMAND — see /var/log/llm-setup.log"; exit $rc' ERR

# Download a file and verify its SHA-256 before it is used.
download_verified() {  # <url> <dest> <sha256>
  if [ -f "$2" ] && echo "$3  $2" | sha256sum -c --status; then
    echo "Already downloaded and verified: $2"
    return 0
  fi
  echo "Downloading $1"
  curl -fL --retry 5 --retry-delay 10 --retry-all-errors -o "$2.part" "$1"
  if ! echo "$3  $2.part" | sha256sum -c --status; then
    rm -f "$2.part"
    llm_fail "SHA-256 mismatch for $1 (expected $3)"
  fi
  mv "$2.part" "$2"
}

# Fetch an apt signing key, check its fingerprint, install it as a keyring.
apt_key_verified() {  # <url> <fingerprint> <keyring-path>
  local tmp fpr
  tmp=$(mktemp -d)
  curl -fsSL --retry 5 "$1" -o "$tmp/key"
  fpr=$(GNUPGHOME="$tmp" gpg --batch --show-keys --with-colons "$tmp/key" | awk -F: '/^fpr:/{print $10; exit}')
  if [ "$fpr" != "$2" ]; then
    rm -rf "$tmp"
    llm_fail "Signing key from $1 has fingerprint ${fpr:-<none>}, expected $2"
  fi
  install -d -m 0755 "$(dirname "$3")"
  GNUPGHOME="$tmp" gpg --batch --yes --dearmor -o "$3" "$tmp/key"
  chmod 0644 "$3"
  rm -rf "$tmp"
}

# Poll an HTTP endpoint until it answers 2xx or the timeout (seconds) passes.
wait_http() {  # <url> <timeout-seconds>
  local deadline=$(( $(date +%s) + $2 ))
  while [ "$(date +%s)" -lt "$deadline" ]; do
    if curl -fsS -o /dev/null --max-time 10 "$1"; then
      return 0
    fi
    sleep 5
  done
  return 1
}

# Send one short chat completion to prove the model actually loads and answers.
smoke_test_chat() {  # <base-url> <model-name>
  python3 - "$1" "$2" <<'SMOKE_PY'
import json, sys, urllib.request
base, model = sys.argv[1], sys.argv[2]
payload = {"model": model, "messages": [{"role": "user", "content": "Reply with OK."}], "max_tokens": 4}
req = urllib.request.Request(base + "/v1/chat/completions", data=json.dumps(payload).encode(),
                             headers={"Content-Type": "application/json"})
with urllib.request.urlopen(req, timeout=1200) as resp:
    body = json.load(resp)
print("Smoke test reply:", (body["choices"][0]["message"].get("content") or "")[:80])
SMOKE_PY
}

ensure_docker() {
  if command -v docker >/dev/null 2>&1; then
    echo "Docker already installed"
  else
    echo 'Installing Docker...'
    curl -fsSL https://get.docker.com -o /tmp/get-docker.sh
    sh /tmp/get-docker.sh
  fi
  systemctl enable docker
  systemctl start docker
  for i in $(seq 1 20); do
    docker info >/dev/null 2>&1 && return 0
    sleep 3
  done
  llm_fail "Docker daemon did not start"
}

# Wait for the dpkg lock instead of failing while unattended-upgrades runs.
echo 'DPkg::Lock::Timeout "900";' > /etc/apt/apt.conf.d/90depl0y-lock-timeout

RESUMED=0
if [ -f "$RESUME_MARKER" ]; then
  RESUMED=1
  rm -f "$RESUME_MARKER"
  systemctl disable depl0y-llm-setup-resume.service
  echo "=== Resuming LLM setup after the GPU driver reboot: $(date) ==="
fi

echo "=== LLM Auto-Setup Starting: $(date) ==="
llm_stage init "Preparing the VM"

# Create swap file early to prevent OOM during PyTorch/model installation.
# pip installing PyTorch + loading a model can easily exhaust 8-16 GB RAM.
if [ ! -f /swapfile ]; then
  SWAP_GB=4
  FREE_GB=$(df -BG / | awk 'NR==2{gsub("G","",$4); print $4}')
  if [ "${FREE_GB:-0}" -gt 6 ]; then
    echo "Creating ${SWAP_GB}G swap file (${FREE_GB}G disk free)..."
    fallocate -l ${SWAP_GB}G /swapfile 2>/dev/null \
      || dd if=/dev/zero of=/swapfile bs=1M count=$((SWAP_GB*1024)) status=none
    chmod 600 /swapfile
    mkswap /swapfile
    swapon /swapfile
    echo '/swapfile none swap sw 0 0' >> /etc/fstab
    echo "Swap enabled: $(free -h | grep Swap)"
  else
    echo "Low disk space (${FREE_GB}G free), skipping swap"
  fi
fi
'''

# Reboot-and-resume block shared by both GPU vendors. `gpu_ready` is defined
# by the vendor block; __GPU_NAME__ is substituted.
_GPU_REBOOT_IF_NEEDED = r'''
if gpu_ready; then
  echo "__GPU_NAME__ GPU is ready"
else
  if [ "$RESUMED" = 1 ]; then
    llm_fail "The __GPU_NAME__ driver is installed but the GPU is still not usable after a reboot. Check 'dmesg' in the VM and the PCI passthrough / IOMMU setup on the Proxmox node."
  fi
  cat > /etc/systemd/system/depl0y-llm-setup-resume.service << 'RESUME_UNIT_EOF'
[Unit]
Description=Resume Depl0y LLM setup after the GPU driver reboot
After=network-online.target
Wants=network-online.target
ConditionPathExists=/var/lib/depl0y-llm/resume-after-reboot

[Service]
Type=simple
ExecStart=/bin/bash /opt/setup-llm.sh

[Install]
WantedBy=multi-user.target
RESUME_UNIT_EOF
  systemctl daemon-reload
  systemctl enable depl0y-llm-setup-resume.service
  touch "$RESUME_MARKER"
  llm_status rebooting "__GPU_NAME__ driver installed; rebooting the VM to load it. Setup resumes automatically after the reboot."
  trap - ERR
  sleep 5
  systemctl reboot
  exit 0
fi
'''


def _nvidia_driver_lines() -> List[str]:
    return [
        "# ── NVIDIA driver (Ubuntu's signed driver packages via ubuntu-drivers) ──",
        'llm_stage gpu-driver "Installing the NVIDIA driver"',
        "apt-get update -qq",
        "apt-get install -y ubuntu-drivers-common pciutils",
        "if ! lspci -nn | grep -Eqi '\\[03[0-9a-f]{2}\\]: .*\\[10de:[0-9a-f]{4}\\]'; then",
        '  llm_fail "No NVIDIA GPU is visible inside the VM (lspci). Check that the PCI passthrough device is attached to this VM in Proxmox."',
        "fi",
        "gpu_ready() { nvidia-smi -L >/dev/null 2>&1; }",
        "if gpu_ready; then",
        '  echo "NVIDIA driver already active"',
        "else",
        "  ubuntu-drivers install",
        "  if modprobe nvidia; then",
        '    echo "nvidia kernel module loaded"',
        "  else",
        '    echo "nvidia kernel module not loadable yet; a reboot is needed"',
        "  fi",
        "fi",
        _GPU_REBOOT_IF_NEEDED.replace("__GPU_NAME__", "NVIDIA").strip("\n"),
        "nvidia-smi -L",
        "# Sandboxed services (NoNewPrivileges) cannot run the setuid helper that",
        "# normally creates /dev/nvidia-uvm, so they create the nodes up front.",
        f"cat > {NVIDIA_DEVICES_HELPER} << 'NVIDIA_DEVICES_EOF'",
        "#!/bin/sh",
        "set -e",
        "/sbin/modprobe nvidia",
        "/sbin/modprobe nvidia-uvm",
        "nvidia-smi -L >/dev/null",
        "if [ ! -e /dev/nvidia-uvm ]; then",
        "  major=$(awk '$2==\"nvidia-uvm\" {print $1}' /proc/devices)",
        '  mknod -m 666 /dev/nvidia-uvm c "$major" 0',
        '  mknod -m 666 /dev/nvidia-uvm-tools c "$major" 1',
        "fi",
        "NVIDIA_DEVICES_EOF",
        f"chmod 0755 {NVIDIA_DEVICES_HELPER}",
        NVIDIA_DEVICES_HELPER,
        "",
    ]


def _amd_driver_lines(engine: str) -> List[str]:
    runtime_pkgs = "rocminfo"
    if engine == "llama.cpp":
        # The prebuilt llama.cpp HIP binary links the ROCm HIP runtime,
        # hipBLAS and rocBLAS; other engines bundle their own ROCm libraries.
        runtime_pkgs += " rocm-hip-runtime hipblas rocblas"
    codenames = "|".join(ROCM_UBUNTU_CODENAMES)
    return [
        f"# ── AMD GPU driver {AMDGPU_DRIVER_VERSION} + ROCm {ROCM_VERSION} (AMD's apt repositories) ──",
        f'llm_stage gpu-driver "Installing the AMD GPU driver and ROCm {ROCM_VERSION}"',
        ". /etc/os-release",
        'case "$VERSION_CODENAME" in',
        f"  {codenames}) ;;",
        f'  *) llm_fail "ROCm {ROCM_VERSION} supports Ubuntu 22.04 (jammy) and 24.04 (noble); this VM runs ${{PRETTY_NAME:-an unknown OS}}" ;;',
        "esac",
        "apt-get update -qq",
        "apt-get install -y ca-certificates curl gnupg pciutils",
        "if ! lspci -nn | grep -Eqi '\\[03[0-9a-f]{2}\\]: .*\\[1002:[0-9a-f]{4}\\]'; then",
        '  llm_fail "No AMD GPU is visible inside the VM (lspci). Check that the PCI passthrough device is attached to this VM in Proxmox."',
        "fi",
        f"apt_key_verified {ROCM_KEY_URL} {ROCM_KEY_FINGERPRINT} /etc/apt/keyrings/rocm.gpg",
        "cat > /etc/apt/sources.list.d/amdgpu.list << AMDGPU_LIST_EOF",
        f"deb [arch=amd64 signed-by=/etc/apt/keyrings/rocm.gpg] https://repo.radeon.com/amdgpu/{AMDGPU_DRIVER_VERSION}/ubuntu $VERSION_CODENAME main",
        "AMDGPU_LIST_EOF",
        "cat > /etc/apt/sources.list.d/rocm.list << ROCM_LIST_EOF",
        f"deb [arch=amd64 signed-by=/etc/apt/keyrings/rocm.gpg] https://repo.radeon.com/rocm/apt/{ROCM_VERSION} $VERSION_CODENAME main",
        f"deb [arch=amd64 signed-by=/etc/apt/keyrings/rocm.gpg] https://repo.radeon.com/graphics/{ROCM_VERSION}/ubuntu $VERSION_CODENAME main",
        "ROCM_LIST_EOF",
        "cat > /etc/apt/preferences.d/rocm-pin-600 << 'ROCM_PIN_EOF'",
        "Package: *",
        "Pin: release o=repo.radeon.com",
        "Pin-Priority: 600",
        "ROCM_PIN_EOF",
        "apt-get update -qq",
        "# Kernel headers for DKMS: the running kernel's (if still in the archive)",
        "# and the current generic kernel's (used after the reboot).",
        'KERNEL_PKGS="linux-headers-generic"',
        'for p in "linux-headers-$(uname -r)" "linux-modules-extra-$(uname -r)"; do',
        '  if apt-cache show "$p" >/dev/null 2>&1; then KERNEL_PKGS="$KERNEL_PKGS $p"; fi',
        "done",
        "apt-get install -y $KERNEL_PKGS",
        "apt-get install -y amdgpu-dkms",
        f"apt-get install -y {runtime_pkgs}",
        'echo "/opt/rocm/lib" > /etc/ld.so.conf.d/depl0y-rocm.conf',
        "ldconfig",
        "gpu_ready() { [ -e /dev/kfd ] && /opt/rocm/bin/rocminfo 2>/dev/null | grep -q 'gfx'; }",
        "if ! gpu_ready; then",
        "  if modprobe amdgpu; then",
        '    echo "amdgpu kernel module loaded"',
        "    sleep 3",
        "  else",
        '    echo "amdgpu kernel module not loadable yet; a reboot is needed"',
        "  fi",
        "fi",
        _GPU_REBOOT_IF_NEEDED.replace("__GPU_NAME__", "AMD").strip("\n"),
        "/opt/rocm/bin/rocminfo | grep -E 'Marketing Name|gfx' | head -n 4",
        "",
    ]


def _llama_cpp_lines(model: str, gpu: Optional[str]) -> List[str]:
    src = GGUF_MODELS.get(model)
    if src is None:
        raise ValueError(f"No GGUF source known for llama.cpp model '{model}'")
    variant = {"nvidia": "cuda", "amd": "rocm"}.get(gpu or "", "cpu")
    assets = [LLAMA_CPP_ASSETS[variant]]
    if variant == "cuda":
        assets.append(LLAMA_CPP_ASSETS["cudart"])
    rel_dir = f"/opt/llama.cpp/{LLAMA_CPP_RELEASE}"
    model_path = f"/var/lib/llama/models/{src['file']}"
    model_url = f"https://huggingface.co/{src['repo']}/resolve/{src['revision']}/{src['file']}"
    size_gb = round(src["size_bytes"] / 1e9, 1)
    port = ENGINE_API_PORTS["llama.cpp"]
    gpu_layers = "all" if gpu else "0"

    lines = [
        f"# ── llama.cpp {LLAMA_CPP_RELEASE} ({variant} build) ──",
        f'llm_stage engine-install "Installing llama.cpp {LLAMA_CPP_RELEASE} ({variant} build)"',
        "apt-get update -qq",
        "apt-get install -y curl ca-certificates libgomp1",
        f"install -d -m 0755 /opt/llama.cpp {rel_dir}",
    ]
    for asset in assets:
        tarball = f"/opt/llama.cpp/{asset['file']}"
        lines += [
            f"download_verified {LLAMA_CPP_DOWNLOAD_BASE}/{asset['file']} {tarball} {asset['sha256']}",
            f"tar -xzf {tarball} -C {rel_dir} --strip-components=1",
            f"rm -f {tarball}",
        ]
    lines += [
        f"test -x {rel_dir}/llama-server",
        f"ln -sfn {rel_dir} /opt/llama.cpp/current",
        "ln -sf /opt/llama.cpp/current/llama-server /usr/local/bin/llama-server",
        "if ! id -u llama >/dev/null 2>&1; then",
        "  useradd --system --user-group --home-dir /var/lib/llama --create-home --shell /usr/sbin/nologin llama",
        "fi",
    ]
    if gpu == "amd":
        lines.append("usermod -aG render,video llama")
    lines += [
        "",
        f'llm_stage model-download "Downloading {src["file"]} ({size_gb} GB) from Hugging Face"',
        "install -d -o llama -g llama -m 0750 /var/lib/llama/models",
        f"download_verified {model_url} {model_path} {src['sha256']}",
        f"chown llama:llama {model_path}",
        f"chmod 0640 {model_path}",
        "",
        'llm_stage engine-start "Starting llama-server and loading the model"',
        "cat > /etc/default/llama-server << LLAMA_ENV_EOF",
        "LLAMA_THREADS=$(nproc)",
        "LLAMA_ENV_EOF",
        "cat > /etc/systemd/system/llama-server.service << 'LLAMA_SERVICE_EOF'",
        "[Unit]",
        "Description=llama.cpp server (OpenAI-compatible API)",
        "After=network-online.target",
        "Wants=network-online.target",
        "",
        "[Service]",
        "Type=simple",
        "User=llama",
        "Group=llama",
    ]
    if gpu == "amd":
        lines.append("SupplementaryGroups=render video")
    elif gpu == "nvidia":
        lines.append(f"ExecStartPre=+{NVIDIA_DEVICES_HELPER}")
    lines += [
        "EnvironmentFile=/etc/default/llama-server",
        "ExecStart=/opt/llama.cpp/current/llama-server \\",
        f"    --model {model_path} \\",
        f"    --alias {model} \\",
        f"    --host 0.0.0.0 --port {port} \\",
        "    --ctx-size 4096 \\",
        "    --threads ${LLAMA_THREADS} \\",
        f"    --n-gpu-layers {gpu_layers}",
        "Restart=on-failure",
        "RestartSec=10",
        "NoNewPrivileges=yes",
        "CapabilityBoundingSet=",
        "AmbientCapabilities=",
        "ProtectSystem=strict",
        "ProtectHome=yes",
        "PrivateTmp=yes",
    ]
    if not gpu:
        lines.append("PrivateDevices=yes")
    lines += [
        "ProtectKernelTunables=yes",
        "ProtectKernelModules=yes",
        "ProtectKernelLogs=yes",
        "ProtectControlGroups=yes",
        "ProtectClock=yes",
        "ProtectHostname=yes",
        "RestrictNamespaces=yes",
        "RestrictRealtime=yes",
        "RestrictSUIDSGID=yes",
        "LockPersonality=yes",
        "RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX",
        "SystemCallArchitectures=native",
        "UMask=0077",
        "",
        "[Install]",
        "WantedBy=multi-user.target",
        "LLAMA_SERVICE_EOF",
        "systemctl daemon-reload",
        "systemctl enable llama-server",
        "systemctl restart llama-server",
        f"if ! wait_http http://127.0.0.1:{port}/health 1200; then",
        "  journalctl -u llama-server -n 50 --no-pager",
        '  llm_fail "llama-server did not report healthy within 20 minutes; see journalctl -u llama-server"',
        "fi",
        f"if ! smoke_test_chat http://127.0.0.1:{port} {model}; then",
        '  llm_fail "llama-server is up but the model did not answer a test request; see journalctl -u llama-server"',
        "fi",
        f'echo "llama-server is serving {model} on port {port}"',
        "",
    ]
    return lines


def _nvidia_container_toolkit_lines() -> List[str]:
    v = NVIDIA_CTK_VERSION
    return [
        f'llm_stage engine-install "Installing the NVIDIA Container Toolkit {v}"',
        f"apt_key_verified {NVIDIA_CTK_REPO}/gpgkey {NVIDIA_CTK_KEY_FINGERPRINT} "
        "/usr/share/keyrings/nvidia-container-toolkit-keyring.gpg",
        "echo 'deb [signed-by=/usr/share/keyrings/nvidia-container-toolkit-keyring.gpg] "
        f"{NVIDIA_CTK_REPO}/stable/deb/$(ARCH) /' > /etc/apt/sources.list.d/nvidia-container-toolkit.list",
        "apt-get update -qq",
        f"apt-get install -y nvidia-container-toolkit={v} nvidia-container-toolkit-base={v} "
        f"libnvidia-container-tools={v} libnvidia-container1={v}",
        "nvidia-ctk runtime configure --runtime=docker",
        "systemctl restart docker",
        "",
    ]


def _localai_lines(model: str, gpu: Optional[str]) -> List[str]:
    gallery_name = LOCALAI_GALLERY_MODELS.get(model)
    if gallery_name is None:
        raise ValueError(f"No LocalAI gallery model known for '{model}'")
    image = LOCALAI_IMAGES[gpu or "cpu"]
    port = ENGINE_API_PORTS["localai"]
    gpu_flags = {
        "nvidia": "--gpus all ",
        "amd": "--device=/dev/kfd --device=/dev/dri --group-add=video ",
    }.get(gpu or "", "")

    lines = [
        f"# ── LocalAI {LOCALAI_VERSION} ──",
        'llm_stage engine-install "Installing Docker for LocalAI"',
        "ensure_docker",
    ]
    if gpu == "nvidia":
        lines += _nvidia_container_toolkit_lines()
    lines += [
        f'llm_stage engine-install "Pulling the LocalAI image {image}"',
        f"docker pull {image}",
        "install -d -m 0755 /var/lib/localai /var/lib/localai/models",
        "cat > /etc/systemd/system/localai.service << 'LOCALAI_SERVICE_EOF'",
        "[Unit]",
        "Description=LocalAI (OpenAI-compatible API) in Docker",
        "After=docker.service network-online.target",
        "Requires=docker.service",
        "Wants=network-online.target",
        "",
        "[Service]",
        "Type=simple",
        "ExecStartPre=-/usr/bin/docker rm -f local-ai",
        f"ExecStart=/usr/bin/docker run --rm --name local-ai -p {port}:8080 {gpu_flags}\\",
        "    -v /var/lib/localai/models:/models -v localai-backends:/backends \\",
        f"    {image} run --models-path /models {gallery_name}",
        "ExecStop=/usr/bin/docker stop local-ai",
        "Restart=on-failure",
        "RestartSec=15",
        "TimeoutStartSec=300",
        "",
        "[Install]",
        "WantedBy=multi-user.target",
        "LOCALAI_SERVICE_EOF",
        "systemctl daemon-reload",
        "systemctl enable localai",
        "systemctl restart localai",
        "",
        f'llm_stage model-download "LocalAI is installing {gallery_name} from its model gallery"',
        "localai_has_model() {",
        f"  curl -fsS --max-time 10 http://127.0.0.1:{port}/v1/models 2>/dev/null \\",
        "    | python3 -c 'import json,sys; ids=[m.get(\"id\") for m in json.load(sys.stdin).get(\"data\", [])]; sys.exit(0 if sys.argv[1] in ids else 1)' \"$1\"",
        "}",
        "LOCALAI_DEADLINE=$(( $(date +%s) + 5400 ))",
        f'until localai_has_model "{gallery_name}"; do',
        '  if [ "$(date +%s)" -ge "$LOCALAI_DEADLINE" ]; then',
        "    journalctl -u localai -n 80 --no-pager",
        f'    llm_fail "LocalAI did not list {gallery_name} within 90 minutes; see journalctl -u localai"',
        "  fi",
        "  sleep 15",
        "done",
        f'llm_stage engine-start "Loading {gallery_name} in LocalAI"',
        f'if ! smoke_test_chat http://127.0.0.1:{port} "{gallery_name}"; then',
        "  journalctl -u localai -n 80 --no-pager",
        f'  llm_fail "LocalAI lists {gallery_name} but the model did not answer a test request; see journalctl -u localai"',
        "fi",
        f'echo "LocalAI is serving {gallery_name} on port {port}"',
        "",
    ]
    return lines


def _vllm_lines(model: str, gpu: Optional[str]) -> List[str]:
    src = VLLM_MODELS.get(model)
    if src is None:
        raise ValueError(f"No Hugging Face model known for vLLM model '{model}'")
    if gpu != "nvidia":
        raise ValueError("vLLM is only deployed with an NVIDIA GPU")
    port = ENGINE_API_PORTS["vllm"]
    return [
        f"# ── vLLM {VLLM_VERSION} ──",
        f'llm_stage engine-install "Installing vLLM {VLLM_VERSION}"',
        "if ! python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)'; then",
        f'  llm_fail "vLLM {VLLM_VERSION} needs Python 3.11 or newer (Ubuntu 24.04); this VM has $(python3 -V 2>&1)"',
        "fi",
        "apt-get update -qq",
        "# python3-dev + build-essential: Triton compiles small CUDA launchers at runtime",
        "apt-get install -y python3-pip python3-venv python3-dev build-essential",
        "if ! id -u vllm >/dev/null 2>&1; then",
        "  useradd --system --user-group --home-dir /var/lib/vllm --create-home --shell /usr/sbin/nologin vllm",
        "fi",
        "python3 -m venv /opt/vllm-env",
        "/opt/vllm-env/bin/pip install --upgrade pip",
        f'/opt/vllm-env/bin/pip install "vllm=={VLLM_VERSION}"',
        "",
        f'llm_stage model-download "Downloading {src["repo"]} from Hugging Face"',
        "runuser -u vllm -- env HF_HOME=/var/lib/vllm/hf /opt/vllm-env/bin/python -c "
        "'import sys; from huggingface_hub import snapshot_download; "
        "print(snapshot_download(repo_id=sys.argv[1], revision=sys.argv[2]))' "
        f"{src['repo']} {src['revision']}",
        "",
        'llm_stage engine-start "Starting vLLM and loading the model onto the GPU"',
        "cat > /etc/systemd/system/vllm.service << 'VLLM_SERVICE_EOF'",
        "[Unit]",
        "Description=vLLM OpenAI-compatible API server",
        "After=network-online.target",
        "Wants=network-online.target",
        "",
        "[Service]",
        "Type=simple",
        "User=vllm",
        "Group=vllm",
        "Environment=HOME=/var/lib/vllm",
        "Environment=HF_HOME=/var/lib/vllm/hf",
        "Environment=HF_HUB_OFFLINE=1",
        "Environment=VLLM_NO_USAGE_STATS=1",
        f"ExecStartPre=+{NVIDIA_DEVICES_HELPER}",
        f"ExecStart=/opt/vllm-env/bin/vllm serve {src['repo']} \\",
        f"    --revision {src['revision']} \\",
        f"    --served-model-name {src['served_name']} \\",
        f"    --host 0.0.0.0 --port {port} \\",
        f"    --max-model-len {VLLM_MAX_MODEL_LEN}",
        "Restart=on-failure",
        "RestartSec=15",
        "NoNewPrivileges=yes",
        "CapabilityBoundingSet=",
        "ProtectSystem=strict",
        "ReadWritePaths=/var/lib/vllm",
        "ProtectHome=yes",
        "PrivateTmp=yes",
        "ProtectKernelTunables=yes",
        "ProtectKernelModules=yes",
        "ProtectControlGroups=yes",
        "RestrictSUIDSGID=yes",
        "LockPersonality=yes",
        "",
        "[Install]",
        "WantedBy=multi-user.target",
        "VLLM_SERVICE_EOF",
        "systemctl daemon-reload",
        "systemctl enable vllm",
        "systemctl restart vllm",
        f"if ! wait_http http://127.0.0.1:{port}/health 1800; then",
        "  journalctl -u vllm -n 80 --no-pager",
        '  llm_fail "vLLM did not report healthy within 30 minutes; see journalctl -u vllm"',
        "fi",
        f'if ! smoke_test_chat http://127.0.0.1:{port} "{src["served_name"]}"; then',
        '  llm_fail "vLLM is up but the model did not answer a test request; see journalctl -u vllm"',
        "fi",
        f'echo "vLLM is serving {src["served_name"]} on port {port} (OpenAI-compatible)"',
        "",
    ]


class LLMCloudInitService:
    """Generates cloud-init extras for LLM VM deployments."""

    @staticmethod
    def generate_setup_script(
        engine: str,
        model: str,
        ui_type: str,
        gpu_enabled: bool,
        gpu_type: str,
    ) -> str:
        """Return a bash script that installs the LLM engine, pulls the model,
        and optionally deploys a web UI.  The script is designed to run in the
        background after cloud-init so it never blocks VM startup.  It reports
        progress to SETUP_STATUS_FILE and fails loudly (state "failed") instead
        of carrying on when a step breaks."""

        gpu: Optional[str] = gpu_type if gpu_enabled and gpu_type in ("nvidia", "amd") else None

        lines: List[str] = _PREAMBLE.rstrip("\n").split("\n") + [""]

        # GPU driver installation
        if gpu == "nvidia":
            lines += _nvidia_driver_lines()
        elif gpu == "amd":
            lines += _amd_driver_lines(engine)

        # Engine installation
        if engine == "ollama":
            lines += [
                "# Install Ollama",
                'llm_stage engine-install "Installing Ollama"',
                "echo 'Installing Ollama...'",
                OLLAMA_INSTALL,
                "",
                "# Configure Ollama service with performance settings",
                "mkdir -p /etc/systemd/system/ollama.service.d",
                "cat > /etc/systemd/system/ollama.service.d/override.conf << 'OLLAMA_CONF_EOF'",
                "[Service]",
                "# Listen on every interface like the other engines; Ollama defaults to 127.0.0.1.",
                "Environment=\"OLLAMA_HOST=0.0.0.0:11434\"",
                "Environment=\"OLLAMA_MODELS=/usr/share/ollama/.ollama/models\"",
                "Environment=\"OLLAMA_KEEP_ALIVE=0\"",
                "Environment=\"OLLAMA_FLASH_ATTENTION=1\"",
                "Environment=\"OLLAMA_MAX_LOADED_MODELS=1\"",
                "Environment=\"OLLAMA_NUM_PARALLEL=1\"",
                "OLLAMA_CONF_EOF",
                "systemctl daemon-reload",
                "systemctl enable ollama",
                "# The installer already started Ollama; restart so the override applies now.",
                "systemctl restart ollama",
                "# Wait for Ollama daemon to be ready",
                "for i in $(seq 1 30); do",
                "  ollama list >/dev/null 2>&1 && break",
                "  sleep 2",
                "done",
                f'llm_stage model-download "Pulling {model} with Ollama"',
                f'echo "Pulling model: {model} ..."',
                f"OLLAMA_MODELS=/usr/share/ollama/.ollama/models ollama pull {model}",
                "",
                "# ── Thread-count tuning ─────────────────────────────────────────────",
                "# Benchmark a range of num_thread values and pick the fastest.",
                "# Ollama 0.17+ ignores OLLAMA_NUM_THREAD; the only reliable way",
                "# to set it is via a Modelfile PARAMETER.",
                f'llm_stage tuning "Tuning the thread count for {model}"',
                f'echo "=== Tuning thread count for {model} ==="',
                "TOTAL_CPUS=$(nproc --all)",
                'echo "Available vCPUs: $TOTAL_CPUS"',
                "",
                "# Write a small benchmark helper so the loop stays clean",
                "cat > /tmp/bench_ollama.py << 'BENCH_EOF'",
                "import sys, json",
                "try:",
                "    import urllib.request",
                "    model   = sys.argv[1]",
                "    threads = int(sys.argv[2])",
                "    payload = json.dumps({",
                '        "model":   model,',
                '        "prompt":  "Count from 1 to 20 in words.",',
                '        "stream":  False,',
                '        "options": {"num_thread": threads, "num_predict": 40}',
                "    }).encode()",
                '    resp = urllib.request.urlopen("http://localhost:11434/api/generate", data=payload, timeout=120)',
                "    d    = json.loads(resp.read())",
                "    rate = d.get('eval_count', 0) / max(d.get('eval_duration', 1), 1) * 1e9",
                '    print(f"{rate:.2f}")',
                "except Exception as e:",
                '    sys.stderr.write(f"bench error: {e}\\n")',
                '    print("0.0")',
                "BENCH_EOF",
                "",
                "# Candidate thread counts scaled to available vCPUs",
                "if   [ \"$TOTAL_CPUS\" -le 4 ];  then CANDIDATES=\"2 4\"",
                "elif [ \"$TOTAL_CPUS\" -le 8 ];  then CANDIDATES=\"4 6 8\"",
                "elif [ \"$TOTAL_CPUS\" -le 16 ]; then CANDIDATES=\"6 8 10 12\"",
                "else                                  CANDIDATES=\"8 10 12 14 16\"",
                "fi",
                "",
                "BEST_THREADS=8",
                "BEST_RATE=0",
                "",
                "for T in $CANDIDATES; do",
                f'  RATE=$(python3 /tmp/bench_ollama.py "{model}" "$T" 2>/dev/null || echo 0)',
                '  echo "  num_thread=$T: ${RATE} tok/s"',
                "  IS_BETTER=$(python3 -c \"print('yes' if float('$RATE') > float('$BEST_RATE') else 'no')\" 2>/dev/null || echo no)",
                '  if [ "$IS_BETTER" = "yes" ]; then',
                "    BEST_RATE=$RATE",
                "    BEST_THREADS=$T",
                "  fi",
                "done",
                "",
                'echo "Tuning result: $BEST_THREADS threads @ ${BEST_RATE} tok/s"',
                'echo "Applying to Modelfile..."',
                f'echo "FROM {model}"                          > /tmp/Modelfile',
                'echo "PARAMETER num_thread $BEST_THREADS"    >> /tmp/Modelfile',
                'echo "PARAMETER num_ctx 4096"                >> /tmp/Modelfile',
                f"OLLAMA_MODELS=/usr/share/ollama/.ollama/models ollama create {model} -f /tmp/Modelfile",
                "",
                "# Save tuning report",
                "{"  ,
                f'echo "model        : {model}"',
                'echo "vcpus        : $TOTAL_CPUS"',
                'echo "num_thread   : $BEST_THREADS"',
                'echo "rate_tok_s   : $BEST_RATE"',
                'echo "tuned_at     : $(date -u +%Y-%m-%dT%H:%M:%SZ)"',
                "} > /var/log/llm-tuning.log",
                'echo "Tuning report: /var/log/llm-tuning.log"',
                'echo "Model ready!"',
                "",
            ]
        elif engine == "llama.cpp":
            lines += _llama_cpp_lines(model, gpu)
        elif engine == "vllm":
            lines += _vllm_lines(model, gpu)
        elif engine == "localai":
            lines += _localai_lines(model, gpu)

        elif engine == "stable-diffusion":
            # Map model IDs to HuggingFace download URLs
            sd_key = model if model in SD_CHECKPOINTS else "sd-v1.5"
            model_url = sd_checkpoint_url(sd_key)
            model_filename = SD_CHECKPOINTS[sd_key]["file"]
            model_sha256 = SD_CHECKPOINTS[sd_key]["sha256"]
            image_size = 1024 if model == "sdxl" else 512

            # Build SD-compatible ComfyUI default workflow
            sd_workflow = {
                "last_node_id": 9,
                "last_link_id": 9,
                "nodes": [
                    {
                        "id": 4,
                        "type": "CheckpointLoaderSimple",
                        "pos": [26, 474],
                        "size": [315, 98],
                        "flags": {},
                        "order": 0,
                        "mode": 0,
                        "outputs": [
                            {"name": "MODEL", "type": "MODEL", "links": [1], "slot_index": 0},
                            {"name": "CLIP", "type": "CLIP", "links": [3, 5], "slot_index": 1},
                            {"name": "VAE", "type": "VAE", "links": [8], "slot_index": 2},
                        ],
                        "properties": {"Node name for S&R": "CheckpointLoaderSimple"},
                        "widgets_values": [model_filename],
                    },
                    {
                        "id": 6,
                        "type": "CLIPTextEncode",
                        "pos": [415, 186],
                        "size": [422, 164],
                        "flags": {},
                        "order": 2,
                        "mode": 0,
                        "inputs": [{"name": "clip", "type": "CLIP", "link": 3}],
                        "outputs": [
                            {"name": "CONDITIONING", "type": "CONDITIONING", "links": [4], "slot_index": 0}
                        ],
                        "properties": {"Node name for S&R": "CLIPTextEncode"},
                        "widgets_values": ["masterpiece, best quality, beautiful scenery"],
                    },
                    {
                        "id": 7,
                        "type": "CLIPTextEncode",
                        "pos": [415, 378],
                        "size": [422, 164],
                        "flags": {},
                        "order": 3,
                        "mode": 0,
                        "inputs": [{"name": "clip", "type": "CLIP", "link": 5}],
                        "outputs": [
                            {"name": "CONDITIONING", "type": "CONDITIONING", "links": [6], "slot_index": 0}
                        ],
                        "properties": {"Node name for S&R": "CLIPTextEncode"},
                        "widgets_values": ["text, watermark, blurry, low quality"],
                    },
                    {
                        "id": 5,
                        "type": "EmptyLatentImage",
                        "pos": [473, 609],
                        "size": [315, 106],
                        "flags": {},
                        "order": 1,
                        "mode": 0,
                        "outputs": [
                            {"name": "LATENT", "type": "LATENT", "links": [2], "slot_index": 0}
                        ],
                        "properties": {"Node name for S&R": "EmptyLatentImage"},
                        "widgets_values": [image_size, image_size, 1],
                    },
                    {
                        "id": 3,
                        "type": "KSampler",
                        "pos": [863, 186],
                        "size": [315, 262],
                        "flags": {},
                        "order": 4,
                        "mode": 0,
                        "inputs": [
                            {"name": "model", "type": "MODEL", "link": 1},
                            {"name": "positive", "type": "CONDITIONING", "link": 4},
                            {"name": "negative", "type": "CONDITIONING", "link": 6},
                            {"name": "latent_image", "type": "LATENT", "link": 2},
                        ],
                        "outputs": [
                            {"name": "LATENT", "type": "LATENT", "links": [7], "slot_index": 0}
                        ],
                        "properties": {"Node name for S&R": "KSampler"},
                        "widgets_values": [42, "fixed", 20, 7, "euler", "normal", 1.0],
                    },
                    {
                        "id": 8,
                        "type": "VAEDecode",
                        "pos": [1209, 188],
                        "size": [210, 46],
                        "flags": {},
                        "order": 5,
                        "mode": 0,
                        "inputs": [
                            {"name": "samples", "type": "LATENT", "link": 7},
                            {"name": "vae", "type": "VAE", "link": 8},
                        ],
                        "outputs": [
                            {"name": "IMAGE", "type": "IMAGE", "links": [9], "slot_index": 0}
                        ],
                        "properties": {"Node name for S&R": "VAEDecode"},
                    },
                    {
                        "id": 9,
                        "type": "SaveImage",
                        "pos": [1451, 189],
                        "size": [210, 58],
                        "flags": {},
                        "order": 6,
                        "mode": 0,
                        "inputs": [{"name": "images", "type": "IMAGE", "link": 9}],
                        "properties": {"Node name for S&R": "SaveImage"},
                        "widgets_values": ["ComfyUI"],
                    },
                ],
                "links": [
                    [1, 4, 0, 3, 0, "MODEL"],
                    [2, 5, 0, 3, 3, "LATENT"],
                    [3, 4, 1, 6, 0, "CLIP"],
                    [4, 6, 0, 3, 1, "CONDITIONING"],
                    [5, 4, 1, 7, 0, "CLIP"],
                    [6, 7, 0, 3, 2, "CONDITIONING"],
                    [7, 3, 0, 8, 0, "LATENT"],
                    [8, 4, 2, 8, 1, "VAE"],
                    [9, 8, 0, 9, 0, "IMAGE"],
                ],
                "groups": [],
                "config": {},
                "extra": {},
                "version": 0.4,
            }
            workflow_json = json.dumps(sd_workflow)

            # Select PyTorch index URL based on GPU type
            if gpu_enabled and gpu_type == "nvidia":
                torch_index = TORCH_INDEX_NVIDIA
                comfyui_args = "--listen 0.0.0.0 --port 8188 --default-workflow /opt/comfyui/default_workflow.json"
            elif gpu_enabled and gpu_type == "amd":
                torch_index = TORCH_INDEX_AMD
                comfyui_args = "--listen 0.0.0.0 --port 8188 --default-workflow /opt/comfyui/default_workflow.json"
            else:
                torch_index = TORCH_INDEX_CPU
                comfyui_args = "--listen 0.0.0.0 --port 8188 --cpu --default-workflow /opt/comfyui/default_workflow.json"

            lines += [
                "# Install ComfyUI (Stable Diffusion image generation)",
                'llm_stage engine-install "Installing ComfyUI and Stable Diffusion"',
                "echo 'Installing ComfyUI and dependencies...'",
                "apt-get update -qq",
                "DEBIAN_FRONTEND=noninteractive apt-get install -y python3-pip python3-venv git wget",
                "",
                "# Clone ComfyUI",
                COMFYUI_CLONE,
                "",
                "# Create venv",
                "python3 -m venv /opt/comfyui-env",
                "/opt/comfyui-env/bin/pip install --upgrade pip",
                "",
                "# Install PyTorch (hardware-specific)",
                f"echo 'Installing PyTorch from {torch_index}...'",
                f"/opt/comfyui-env/bin/pip install torch torchvision torchaudio --index-url {torch_index}",
                "",
                "# Install ComfyUI requirements",
                "/opt/comfyui-env/bin/pip install -r /opt/comfyui/requirements.txt",
                "",
                "# Download SD model checkpoint",
                f'echo "Downloading model: {model} ({model_filename}) ..."',
                "mkdir -p /opt/comfyui/models/checkpoints",
                f"download_verified {model_url} /opt/comfyui/models/checkpoints/{model_filename} {model_sha256}",
                "",
                "# Write SD-compatible default workflow (avoids FLUX 'Missing Models' dialog)",
                "cat > /opt/comfyui/default_workflow.json << 'WORKFLOW_EOF'",
                workflow_json,
                "WORKFLOW_EOF",
                "",
                "# Write comfy.settings.json to suppress 'Missing Models' dialog",
                "mkdir -p /opt/comfyui/user/default",
                'echo \'{"Comfy.InstalledVersion": "0.0.0", "Comfy.TutorialCompleted": true, "Comfy.Workflow.ShowMissingModelsWarning": false}\' > /opt/comfyui/user/default/comfy.settings.json',
                "",
                "# Create ComfyUI systemd service",
                "cat > /etc/systemd/system/comfyui.service << 'COMFY_SERVICE_EOF'",
                "[Unit]",
                "Description=ComfyUI Stable Diffusion Web Interface",
                "After=network.target",
                "",
                "[Service]",
                "Type=simple",
                "User=root",
                "WorkingDirectory=/opt/comfyui",
                f"ExecStart=/opt/comfyui-env/bin/python main.py {comfyui_args}",
                "Restart=on-failure",
                "RestartSec=10",
                "StandardOutput=journal",
                "StandardError=journal",
                "",
                "[Install]",
                "WantedBy=multi-user.target",
                "COMFY_SERVICE_EOF",
                "",
                "systemctl daemon-reload",
                "systemctl enable comfyui",
                "systemctl start comfyui",
                f'echo "ComfyUI started on port 8188 with model: {model}"',
                'echo "Web UI: http://$(hostname -I | awk \'{print $1}\'):8188"',
                "",
            ]

        elif engine == "meme-maker":
            dreamshaper_url = sd_checkpoint_url("dreamshaper-8")
            dreamshaper_sha256 = SD_CHECKPOINTS["dreamshaper-8"]["sha256"]
            if gpu_enabled and gpu_type == "nvidia":
                torch_index = TORCH_INDEX_NVIDIA
                comfyui_args = "--listen 0.0.0.0 --port 8188"
            elif gpu_enabled and gpu_type == "amd":
                torch_index = TORCH_INDEX_AMD
                comfyui_args = "--listen 0.0.0.0 --port 8188"
            else:
                torch_index = TORCH_INDEX_CPU
                comfyui_args = "--listen 0.0.0.0 --port 8188 --cpu"

            meme_app_src = r'''#!/usr/bin/env python3
"""Meme Maker — split-pipeline: LLM captions + textless image + Pillow overlay.

Why we overlay text (avoid garbled AI text)
-------------------------------------------
Diffusion models (DreamShaper, SDXL, etc.) cannot reliably render legible text.
Asking the image model to draw captions produces corrupted, blurry, or hallucinated
lettering. Instead we split responsibilities:
  1. LLM generates ONLY structured caption JSON (top_text / bottom_text).
  2. Image model generates a TEXTLESS scene (negative prompt suppresses all text).
  3. Pillow overlays Impact-style captions on the final image server-side.
"""
import json, io, os, base64, re, random, uuid, threading, time, urllib.request, urllib.error
from flask import Flask, request, jsonify

try:
    from PIL import Image, ImageDraw, ImageFont
    PIL_OK = True
except ImportError:
    PIL_OK = False

app = Flask(__name__)
COMFY_URL  = "http://localhost:8188"
OLLAMA_URL = "http://localhost:11434"

# Strong negative prompt — every text-rendering token suppressed
NEGATIVE_PROMPT = (
    "text, letters, words, captions, subtitles, watermark, logo, brand, "
    "signature, ui, screenshot, title, label, annotation, font, typography, "
    "blurry, low quality, nsfw, deformed, bad anatomy, ugly, duplicate"
)

# ComfyUI workflow dict — __POSITIVE__ / __NEGATIVE__ replaced at runtime
_WF = {
    "4": {"class_type": "CheckpointLoaderSimple",
          "inputs": {"ckpt_name": "DreamShaper_8_pruned.safetensors"}},
    "6": {"class_type": "CLIPTextEncode",
          "inputs": {"text": "__POSITIVE__", "clip": ["4", 1]}},
    "7": {"class_type": "CLIPTextEncode",
          "inputs": {"text": "__NEGATIVE__", "clip": ["4", 1]}},
    "5": {"class_type": "EmptyLatentImage",
          "inputs": {"width": 320, "height": 320, "batch_size": 1}},
    "3": {"class_type": "KSampler",
          "inputs": {"seed": 0, "steps": 6, "cfg": 6.0,
                     "sampler_name": "dpmpp_2m", "scheduler": "karras",
                     "denoise": 1.0, "model": ["4", 0],
                     "positive": ["6", 0], "negative": ["7", 0],
                     "latent_image": ["5", 0]}},
    "8": {"class_type": "VAEDecode",
          "inputs": {"samples": ["3", 0], "vae": ["4", 2]}},
    "9": {"class_type": "SaveImage",
          "inputs": {"images": ["8", 0], "filename_prefix": "meme_raw"}},
}

# In-memory stores (cleared on service restart)
_job_captions  = {}    # pid -> (top_text, bottom_text)
_job_progress  = {}    # pid -> {step, total, status}
_raw_images    = {}    # pid -> bytes  (textless base image for caption regen)
_comfy_active  = False # set True immediately when /generate submits a job; cleared by _track_ws_progress
_llm_active    = False # set True while _call_llm_captions is running; prevents /generate racing with LLM load

FONT_PATHS = [
    "/usr/share/fonts/truetype/msttcorefonts/Impact.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
]


# ── TEXT OVERLAY (Pillow) ─────────────────────────────────────────

def _best_font(size):
    for fp in FONT_PATHS:
        if os.path.exists(fp):
            try:
                return ImageFont.truetype(fp, size)
            except Exception:
                pass
    return ImageFont.load_default()


def _wrap_text(text, max_words=8):
    text = re.sub(r'\s+', ' ', text.upper().strip())
    words = text.split()
    return ' '.join(words[:max_words]) if len(words) > max_words else text


def _draw_meme_line(draw, text, img_w, img_h, position):
    text = _wrap_text(text)
    if not text:
        return
    margin   = max(int(img_h * 0.03), 8)
    max_w    = int(img_w * 0.92)
    start_sz = max(int(img_h * 0.10), 28)
    size = start_sz
    font = _best_font(size)
    while size > 12:
        bbox = draw.textbbox((0, 0), text, font=font)
        if (bbox[2] - bbox[0]) <= max_w:
            break
        size -= 2
        font  = _best_font(size)
    bbox   = draw.textbbox((0, 0), text, font=font)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    x      = (img_w - tw) // 2
    y      = margin if position == "top" else img_h - th - margin
    stroke = max(int(th * 0.14), 2)
    for dx in range(-stroke, stroke + 1):
        for dy in range(-stroke, stroke + 1):
            if dx or dy:
                draw.text((x + dx, y + dy), text, font=font, fill="black")
    draw.text((x, y), text, font=font, fill="white")


def apply_meme_text(img_bytes, top_text, bottom_text):
    """Overlay Impact-style captions on image bytes. Returns PNG bytes."""
    if not PIL_OK or (not top_text and not bottom_text):
        return img_bytes
    try:
        img  = Image.open(io.BytesIO(img_bytes)).convert("RGB")
        draw = ImageDraw.Draw(img)
        w, h = img.size
        if top_text:
            _draw_meme_line(draw, top_text,    w, h, "top")
        if bottom_text:
            _draw_meme_line(draw, bottom_text, w, h, "bottom")
        out = io.BytesIO()
        img.save(out, format="PNG")
        return out.getvalue()
    except Exception:
        return img_bytes


# ── IMAGE PROMPT BUILDER (no text, no captions) ───────────────────

_SCENES = {
    "programmer": "a developer staring at monitors covered in error messages, coffee cups everywhere",
    "developer":  "a developer staring at monitors covered in error messages, coffee cups everywhere",
    "coding":     "a developer staring at monitors covered in error messages, coffee cups everywhere",
    "monday":     "a person looking exhausted at a coffee machine before sunrise",
    "meeting":    "office workers sitting around a conference table looking completely bored",
    "cat":        "a judgy cat staring down from a high shelf with contempt",
    "dog":        "a very excited golden retriever causing cheerful chaos",
    "coffee":     "someone desperately clutching a giant coffee mug with both hands",
    "deadline":   "a developer frantically typing at 3am surrounded by energy drink cans",
    "gym":        "a person doing an intense workout with an expression of absolute agony",
    "food":       "a person reacting dramatically and joyfully to a plate of delicious food",
    "sleep":      "someone refusing to get out of bed despite a blaring alarm clock",
}


def _build_image_prompt(topic, style):
    """Return a descriptive, fully textless scene prompt for the image model."""
    topic_lower = topic.lower()
    scene = None
    for kw, s in _SCENES.items():
        if kw in topic_lower:
            scene = s
            break
    if not scene:
        scene = "a funny expressive reaction scene involving " + topic
    prompt = (
        "high quality humorous photo of " + scene +
        ", meme reaction image, expressive face, sharp focus, "
        "natural lighting, no text, no words, no letters, photorealistic, detailed"
    )
    style_lower = (style or "").lower()
    if style_lower == "surreal":
        prompt += ", surreal dreamlike bizarre"
    elif style_lower == "wholesome":
        prompt += ", warm cheerful heartwarming"
    elif style_lower == "dark humor":
        prompt += ", dramatic dark cinematic"
    elif "programmer" in style_lower or "technical" in style_lower:
        prompt += ", office tech environment, computer screens"
    return prompt


# ── LLM CAPTION GENERATION ───────────────────────────────────────

_CAPTION_SYSTEM = (
    "You are a meme caption writer. You output ONLY valid JSON. "
    "No markdown. No explanation. No extra text."
)

_CAPTION_USER = (
    'Topic: "{topic}"\n'
    'Style: "{style}"\n\n'
    'Output this exact JSON (no other text):\n'
    '{{\n'
    '  "top_text": "ALL CAPS MAX 8 WORDS",\n'
    '  "bottom_text": "ALL CAPS MAX 8 WORDS",\n'
    '  "alternatives": [\n'
    '    {{"top_text": "...", "bottom_text": "..."}},\n'
    '    {{"top_text": "...", "bottom_text": "..."}},\n'
    '    {{"top_text": "...", "bottom_text": "..."}}\n'
    '  ]\n'
    '}}\n\n'
    'Rules:\n'
    '- ALL CAPS\n'
    '- No emojis unless style asks\n'
    '- No punctuation at end of lines\n'
    '- Punchy, funny, relatable\n'
    '- Do NOT describe an image -- captions only\n'
    '- Hard limit: 8 words per line; trim if needed'
)


def _parse_caption_json(text):
    s, e = text.find("{"), text.rfind("}") + 1
    if s < 0 or e <= s:
        return None
    try:
        data = json.loads(text[s:e])
    except Exception:
        return None
    top    = _wrap_text(str(data.get("top_text",    "")))
    bottom = _wrap_text(str(data.get("bottom_text", "")))
    if not top or not bottom:
        return None
    _PLACEHOLDER = {"...", "…", "...", "..."}
    alts = []
    for a in data.get("alternatives", []):
        if not isinstance(a, dict):
            continue
        at = _wrap_text(str(a.get("top_text",    "")))
        ab = _wrap_text(str(a.get("bottom_text", "")))
        # Skip unfilled placeholder alternatives left by truncated output
        if at and ab and at not in _PLACEHOLDER and ab not in _PLACEHOLDER:
            alts.append({"top_text": at, "bottom_text": ab})
    return {"top_text": top, "bottom_text": bottom, "alternatives": alts}


def _call_llm_captions(topic, style, model, extra=""):
    global _llm_active
    _llm_active = True
    try:
        return _call_llm_captions_inner(topic, style, model, extra)
    finally:
        _llm_active = False


def _call_llm_captions_inner(topic, style, model, extra=""):
    user_msg = _CAPTION_USER.format(topic=topic, style=style)
    if extra:
        user_msg += "\n\n" + extra
    # Use stream=True so each token arrives individually — the socket stays active
    # and never triggers a timeout, even on slow CPU-only inference.
    # We accumulate the full text then parse JSON at the end.
    # Cap at 150 tokens; the full caption JSON is ~80-120 tokens.
    # num_ctx=2048: caps KV-cache at ~200 MB instead of the default 32k-128k
    # context window which can consume 4-8 GB and crash a 16 GB VM when loaded
    # alongside ComfyUI. Caption generation needs <400 tokens total, so 2048 is safe.
    NUM_PREDICT = 150
    NUM_CTX = 2048
    for api in ("/api/chat", "/api/generate"):
        try:
            if api == "/api/chat":
                payload = json.dumps({
                    "model": model,
                    "messages": [
                        {"role": "system", "content": _CAPTION_SYSTEM},
                        {"role": "user",   "content": user_msg},
                    ],
                    "stream": True,
                    "options": {"temperature": 0.75, "top_p": 0.9, "num_predict": NUM_PREDICT, "num_ctx": NUM_CTX},
                }).encode()
            else:
                payload = json.dumps({
                    "model": model,
                    "prompt": _CAPTION_SYSTEM + "\n\n" + user_msg,
                    "stream": True,
                    "options": {"temperature": 0.75, "num_predict": NUM_PREDICT, "num_ctx": NUM_CTX},
                }).encode()
            req = urllib.request.Request(
                OLLAMA_URL + api, data=payload,
                headers={"Content-Type": "application/json"}
            )
            text = ""
            # timeout=180: models like qwen2.5:3b take 30-90s to load
            # from disk on a CPU-only VM before the first token arrives.
            # Per-token latency once streaming starts is well under 180s.
            with urllib.request.urlopen(req, timeout=180) as r:
                for raw_line in r:
                    line = raw_line.strip()
                    if not line:
                        continue
                    try:
                        chunk = json.loads(line)
                    except Exception:
                        continue
                    token = (chunk.get("message", {}).get("content")
                             or chunk.get("response", ""))
                    text += token
                    if chunk.get("done"):
                        break
            parsed = _parse_caption_json(text.strip())
            if parsed:
                return parsed
        except Exception:
            continue
    return None


def _kill_ollama_runner():
    """Kill the Ollama runner subprocess (llama.cpp process that holds model weights).
    This is the only reliable way to free model RAM before ComfyUI runs —
    the Ollama API has race conditions where /api/ps shows empty while the
    runner is still loading and holding gigabytes of malloc'd memory.
    The meme-app runs as root so no sudo needed.
    The parent 'ollama serve' process stays alive and respawns a runner on next use."""
    import subprocess
    # Use the full binary path to avoid matching shell scripts/commands that
    # contain "ollama runner" as text in their arguments.
    try:
        subprocess.run(["pkill", "-9", "-f", "/usr/local/bin/ollama runner"],
                       capture_output=True, timeout=5)
    except Exception:
        pass
    # Wait for the process to die and the kernel to reclaim its malloc'd pages
    deadline = time.time() + 10
    while time.time() < deadline:
        try:
            result = subprocess.run(["pgrep", "-f", "/usr/local/bin/ollama runner"],
                                    capture_output=True, timeout=3)
            if result.returncode != 0:
                break  # no runner found — memory freed
        except Exception:
            break
        time.sleep(0.5)
    time.sleep(1)  # extra buffer


def _unload_model(model):
    """Evict large models from Ollama RAM so ComfyUI has headroom.
    Uses _kill_ollama_runner() which directly kills the llama.cpp subprocess —
    more reliable than the API which has a race window while the runner is loading.
    Small models (<=3GB) are skipped — cheap to reload and low memory impact."""
    _SMALL = {"llama3.2:1b", "llama3.2:1b-instruct-q8_0", "llama3.2:3b"}
    if model in _SMALL:
        return
    _kill_ollama_runner()


def _free_comfy():
    """Tell ComfyUI to release its loaded model weights from RAM.
    Called before LLM inference so the two large models don't coexist.
    Skipped if ComfyUI has an active or queued job (would abort it).
    Waits up to 8s for memory to actually be released after the call."""
    try:
        with urllib.request.urlopen(COMFY_URL + "/queue", timeout=3) as r:
            q = json.loads(r.read())
        if q.get("queue_running") or q.get("queue_pending"):
            return  # generation in progress — don't free
    except Exception:
        return
    try:
        payload = json.dumps({"unload_models": True, "free_memory": True}).encode()
        urllib.request.urlopen(
            urllib.request.Request(
                COMFY_URL + "/free", data=payload,
                headers={"Content-Type": "application/json"}
            ), timeout=10
        )
        time.sleep(3)  # give ComfyUI time to actually release pages
    except Exception:
        pass


HTML = """<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Meme Maker</title>
<style>
*{box-sizing:border-box;margin:0;padding:0}
body{font-family:system-ui,sans-serif;background:#0d1117;color:#e6edf3;padding:20px;max-width:860px;margin:0 auto}
h1{color:#58a6ff;margin-bottom:20px;font-size:1.6rem}
.card{background:#161b22;border:1px solid #30363d;border-radius:8px;padding:20px;margin-bottom:16px}
label{display:block;font-size:12px;font-weight:600;text-transform:uppercase;letter-spacing:.5px;color:#8b949e;margin-bottom:6px;margin-top:14px}
label:first-child{margin-top:0}
input[type=text],select{width:100%;padding:8px 12px;background:#0d1117;border:1px solid #30363d;color:#e6edf3;border-radius:6px;font-size:14px}
.hint{font-size:11px;color:#8b949e;margin-top:4px}
.btn-row{display:flex;gap:10px;margin-top:16px;flex-wrap:wrap}
button{padding:9px 18px;border:none;border-radius:6px;cursor:pointer;font-size:14px;font-weight:500}
.btn-primary{background:#238636;color:#fff}.btn-primary:hover{background:#2ea043}
.btn-secondary{background:#21262d;color:#e6edf3;border:1px solid #30363d}.btn-secondary:hover{background:#30363d}
.btn-regen{background:#1f6feb;color:#fff}.btn-regen:hover{background:#388bfd}
.btn-sm{padding:6px 14px;font-size:13px}
.status{padding:10px 14px;border-radius:6px;font-size:14px;margin-top:12px}
.status-info{background:#0c2d6b;color:#58a6ff;border:1px solid #1f4a9b}
.status-error{background:#3b0a0a;color:#f85149;border:1px solid #6e1a1a}
.suggestion{display:flex;align-items:center;gap:12px;padding:12px;background:#0d1117;border:1px solid #30363d;border-radius:6px;margin-bottom:8px}
.suggestion-text{flex:1;font-size:13px}
.sugg-caps{font-weight:700;font-size:14px;margin-bottom:4px}
.sugg-sub{color:#8b949e;font-size:12px}
.use-btn{padding:6px 14px;background:#1f6feb;color:#fff;border:none;border-radius:5px;cursor:pointer;font-size:13px;white-space:nowrap}
.use-btn:hover{background:#388bfd}
.result-img{max-width:100%;border-radius:8px;display:block;margin-bottom:12px}
.dl-btn{padding:8px 16px;background:#21262d;color:#e6edf3;border:1px solid #30363d;border-radius:6px;cursor:pointer;text-decoration:none;font-size:13px;display:inline-block}
.dl-btn:hover{background:#30363d}
h2{font-size:1rem;color:#8b949e;font-weight:600;margin-bottom:12px}
.caption-bar{background:#0d1117;border:1px solid #30363d;border-radius:6px;padding:8px 12px;margin-bottom:12px;font-size:13px}
.caption-bar strong{color:#58a6ff}
</style>
</head>
<body>
<h1>Meme Maker</h1>
<div class="card">
  <label>Topic</label>
  <input type="text" id="topic" placeholder="e.g. Monday morning, programmer life, cats..." />
  <label>Style</label>
  <select id="style">
    <option>Any</option><option>Classic</option><option>Surreal</option>
    <option>Dark Humor</option><option>Wholesome</option><option>Technical / Programmer</option>
  </select>
  <label>AI Model</label>
  <select id="llm"><option value="">Loading...</option></select>
  <div class="hint" id="llmHint"></div>
  <div class="btn-row">
    <button id="btnSuggest" class="btn-primary" onclick="getSuggestions()">Get Suggestions</button>
    <button id="btnRandom" class="btn-secondary" onclick="generateRandom()">Generate Random</button>
  </div>
</div>
<div id="status" style="display:none" class="status"></div>
<div id="progWrap" style="display:none;background:#21262d;border-radius:4px;height:10px;margin-top:8px;overflow:hidden">
  <div id="progBar" style="height:100%;background:linear-gradient(90deg,#1f6feb,#58a6ff);border-radius:4px;transition:width 0.5s ease;width:0%"></div>
</div>
<div id="suggestions" class="card" style="display:none">
  <h2 id="suggHeader">Suggestions</h2>
  <div id="suggList"></div>
</div>
<div id="resultCard" class="card" style="display:none">
  <h2>Generated Meme</h2>
  <div id="captionBar" class="caption-bar" style="display:none"></div>
  <img id="resultImg" class="result-img" />
  <div class="btn-row">
    <button class="btn-regen btn-sm" onclick="regenCaptions()">Regenerate Captions</button>
    <button class="btn-secondary btn-sm" onclick="regenImage()">Regenerate Image</button>
    <a id="dlLink" download="meme.png" class="dl-btn">Download</a>
  </div>
</div>
<script>
var _suggs=[];
var _genPoller=null;
var _genStart=0;
var _currentPid='';
var _currentTop='';
var _currentBottom='';
var _currentImagePrompt='';
var _currentModel='';

function showStatus(msg,isErr){var el=document.getElementById('status');el.textContent=msg;el.className='status '+(isErr?'status-error':'status-info');el.style.display='block';}
function hideStatus(){document.getElementById('status').style.display='none';document.getElementById('progWrap').style.display='none';document.getElementById('progBar').style.width='0%';}
function showProgress(msg,pct){showStatus(msg,false);if(pct!==undefined){document.getElementById('progWrap').style.display='block';document.getElementById('progBar').style.width=pct+'%';}}

function loadModels(){
  fetch('/models').then(function(r){return r.json();}).then(function(d){
    var sel=document.getElementById('llm');sel.innerHTML='';
    var models=d.models||[];
    if(!models.length){sel.innerHTML='<option value="">No models installed</option>';document.getElementById('llmHint').textContent='No Ollama models -- AI captions disabled';return;}
    models.forEach(function(m){var o=document.createElement('option');o.value=m.id;o.textContent=m.name;sel.appendChild(o);});
    document.getElementById('llmHint').textContent='Captions generated by selected model; image model is always textless';
  }).catch(function(){
    document.getElementById('llm').innerHTML='<option value="">Ollama unavailable</option>';
    document.getElementById('llmHint').textContent='Ollama not running -- AI captions disabled';
  });
}
window.addEventListener('DOMContentLoaded',loadModels);

function displaySuggestions(items,label){
  _suggs=items;
  var h=document.getElementById('suggHeader');if(h&&label)h.textContent=label;
  var list=document.getElementById('suggList');list.innerHTML='';
  items.forEach(function(s,i){
    var el=document.createElement('div');el.className='suggestion';
    var btn=document.createElement('button');btn.className='use-btn';btn.textContent='Use';
    btn.onclick=(function(idx){return function(){useSugg(idx);};})(i);
    var top=s.top_text||s.caption_top||'';
    var bot=s.bottom_text||s.caption_bottom||'';
    var alts=s.alternatives&&s.alternatives.length?' (+'+s.alternatives.length+' alternatives)':'';
    var txt=document.createElement('div');txt.className='suggestion-text';
    txt.innerHTML='<div class="sugg-caps">'+top+' / '+bot+'</div><div class="sugg-sub">'+alts+'</div>';
    el.appendChild(txt);el.appendChild(btn);list.appendChild(el);
  });
  document.getElementById('suggestions').style.display='block';
}

async function getSuggestions(){
  var topic=document.getElementById('topic').value.trim();
  var style=document.getElementById('style').value;
  var model=document.getElementById('llm').value;
  if(!topic){showStatus('Please enter a topic.',true);return;}
  showProgress('Getting template suggestions...');
  try{
    var r=await fetch('/suggest',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({topic:topic,style:style})});
    var d=await r.json();
    displaySuggestions(d.suggestions,'Template Suggestions');
    hideStatus();
    if(model){
      showProgress('Getting AI captions...');
      var _aiStart=Date.now();
      var _aiTimer=setInterval(function(){
        var elapsed=Math.round((Date.now()-_aiStart)/1000);
        if(elapsed>15)showProgress('Getting AI captions... (loading model, '+elapsed+'s)');
      },3000);
      fetch('/suggest/ai',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({topic:topic,style:style,model:model})})
        .then(function(r){return r.json().then(function(d){return {ok:r.ok,status:r.status,d:d};});})
        .then(function(res){
          clearInterval(_aiTimer);
          var d=res.d;
          if(!res.ok){showStatus(d.error||'AI captions failed',true);return;}
          if(d.top_text){
            var items=[{top_text:d.top_text,bottom_text:d.bottom_text,image_prompt:d.image_prompt,alternatives:d.alternatives||[]}];
            (d.alternatives||[]).forEach(function(a){items.push({top_text:a.top_text,bottom_text:a.bottom_text,image_prompt:d.image_prompt,alternatives:[]});});
            displaySuggestions(items,'AI Suggestions');
          }
          hideStatus();
        })
        .catch(function(e){clearInterval(_aiTimer);showStatus('AI captions error: '+e.message,true);});
    }
  }catch(e){showStatus('Error: '+e.message,true);}
}

function useSugg(i){
  var s=_suggs[i];
  var top=s.top_text||s.caption_top||'';
  var bot=s.bottom_text||s.caption_bottom||'';
  var imgPrompt=s.image_prompt||('funny meme scene about '+document.getElementById('topic').value);
  var model=document.getElementById('llm').value;
  doGenerate(imgPrompt,top,bot,model);
}

async function generateRandom(){
  var topic=document.getElementById('topic').value.trim()||'internet humor';
  var style=document.getElementById('style').value;
  var model=document.getElementById('llm').value;
  var top='',bot='',imgPrompt='';
  showProgress('Getting AI captions...');
  if(model){
    var _rndStart=Date.now();
    var _rndTimer=setInterval(function(){
      var elapsed=Math.round((Date.now()-_rndStart)/1000);
      if(elapsed>15)showProgress('Getting AI captions... (loading model, '+elapsed+'s)');
    },3000);
    try{
      var r=await fetch('/suggest/ai',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({topic:topic,style:style,model:model})});
      var d=await r.json();
      if(d.top_text){top=d.top_text;bot=d.bottom_text;imgPrompt=d.image_prompt||'';}
    }catch(e){}
    clearInterval(_rndTimer);
  }
  if(!imgPrompt){
    var r2=await fetch('/suggest',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({topic:topic,style:style})});
    var d2=await r2.json();
    if(d2.image_prompt)imgPrompt=d2.image_prompt;
  }
  doGenerate(imgPrompt||('high quality humorous photo of a funny scene about '+topic+', no text, no words'),top,bot,model);
}

async function doGenerate(imagePrompt,topText,bottomText,model){
  if(_genPoller){clearInterval(_genPoller);_genPoller=null;}
  _currentImagePrompt=imagePrompt;_currentTop=topText;_currentBottom=bottomText;
  if(model)_currentModel=model;
  _lockGenButtons(true);
  showProgress('Submitting to image generator...',1);
  try{
    var r=await fetch('/generate',{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({image_prompt:imagePrompt,top_text:topText,bottom_text:bottomText,model:_currentModel||'llama3.2:1b'})});
    var d=await r.json();if(!r.ok)throw new Error(d.error||'Failed');
    _currentPid=d.prompt_id;
    _genStart=Date.now();
    showProgress('In queue...',2);
    _genPoller=setInterval(function(){pollProgress(_currentPid);},2000);
  }catch(e){_lockGenButtons(false);showStatus('Error: '+e.message,true);}
}

async function regenCaptions(){
  if(!_currentPid){showStatus('Generate an image first.',true);return;}
  var model=document.getElementById('llm').value;
  var topic=document.getElementById('topic').value.trim()||'internet humor';
  var style=document.getElementById('style').value;
  showStatus('Regenerating captions...',false);
  try{
    var r=await fetch('/captions/regen',{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({prompt_id:_currentPid,topic:topic,style:style,model:model||'llama3.2:1b'})});
    var d=await r.json();if(!r.ok)throw new Error(d.error||'Failed');
    _currentTop=d.caption.top_text;_currentBottom=d.caption.bottom_text;
    setResult(d.meme_b64,d.caption);hideStatus();
  }catch(e){showStatus('Error: '+e.message,true);}
}

function regenImage(){
  if(!_currentImagePrompt){showStatus('Generate an image first.',true);return;}
  doGenerate(_currentImagePrompt,_currentTop,_currentBottom);
}

function setResult(b64,caption){
  var img=document.getElementById('resultImg');
  img.src='data:image/png;base64,'+b64;
  var bar=document.getElementById('captionBar');
  if(caption&&(caption.top_text||caption.bottom_text)){
    bar.innerHTML='<strong>TOP:</strong> '+(caption.top_text||'(none)')+'&nbsp;&nbsp;<strong>BOTTOM:</strong> '+(caption.bottom_text||'(none)');
    bar.style.display='block';
  }else{bar.style.display='none';}
  var bytes=atob(b64),arr=new Uint8Array(bytes.length);
  for(var i=0;i<bytes.length;i++)arr[i]=bytes.charCodeAt(i);
  var blob=new Blob([arr],{type:'image/png'});
  var dl=document.getElementById('dlLink');
  if(dl._blobUrl)URL.revokeObjectURL(dl._blobUrl);
  dl._blobUrl=URL.createObjectURL(blob);dl.href=dl._blobUrl;
  document.getElementById('resultCard').style.display='block';
  img.scrollIntoView({behavior:'smooth'});
}

function _lockGenButtons(lock){
  var s=document.getElementById('btnSuggest'),r=document.getElementById('btnRandom');
  if(!s||!r)return;
  s.disabled=lock;r.disabled=lock;
  s.title=lock?'Wait for image generation to finish':'';
  r.title=lock?'Wait for image generation to finish':'';
}

var _pollFailCount=0;
function pollProgress(pid){
  var elapsed=Math.floor((Date.now()-_genStart)/1000);
  fetch('/progress/'+pid).then(function(r){return r.json();}).then(function(d){
    _pollFailCount=0;
    if(d.status==='done'){
      clearInterval(_genPoller);_genPoller=null;hideStatus();
      _lockGenButtons(false);
      if(d.prompt_id)_currentPid=d.prompt_id;
      setResult(d.image_b64,d.caption);
    }else if(d.status==='error'){
      clearInterval(_genPoller);_genPoller=null;
      _lockGenButtons(false);
      showStatus('Generation failed: '+(d.error||'unknown'),true);
    }else if(d.status==='running'){
      var step=d.step||0,total=d.total||6,pct=d.pct||0;
      if(step>0){showProgress('Generating... Step '+step+'/'+total+' ('+pct+'%)',pct);}
      else{showProgress('Generating... '+elapsed+'s elapsed -- loading model',5);}
    }else{
      showProgress('In queue... '+elapsed+'s',2);
    }
  }).catch(function(){
    _pollFailCount++;
    if(_pollFailCount>=5){clearInterval(_genPoller);_genPoller=null;_lockGenButtons(false);showStatus('Lost connection after '+elapsed+'s -- refresh and retry.',true);}
  });
}
</script>
</body>
</html>"""


# ── COMFYUI HELPERS ───────────────────────────────────────────────

def _submit_comfy(image_prompt):
    """Submit a textless-image job to ComfyUI. Returns (pid, client_id)."""
    wf = json.loads(json.dumps(_WF))  # deep copy
    wf["6"]["inputs"]["text"] = image_prompt
    wf["7"]["inputs"]["text"] = NEGATIVE_PROMPT
    wf["3"]["inputs"]["seed"] = random.randint(0, 2 ** 32 - 1)
    client_id = uuid.uuid4().hex
    payload   = json.dumps({"prompt": wf, "client_id": client_id}).encode()
    req = urllib.request.Request(
        COMFY_URL + "/prompt", data=payload,
        headers={"Content-Type": "application/json"}
    )
    with urllib.request.urlopen(req, timeout=60) as r:
        result = json.loads(r.read())
    pid = result.get("prompt_id")
    if not pid:
        raise RuntimeError("No prompt_id from ComfyUI")
    return pid, client_id


def _track_ws_progress(pid, client_id):
    import websocket as _ws
    global _comfy_active
    prog = _job_progress.setdefault(pid, {"step": 0, "total": 6, "status": "queued"})
    def on_msg(ws, msg):
        global _comfy_active
        try:
            d = json.loads(msg)
            t = d.get("type", "")
            v = d.get("data", {})
            if v.get("prompt_id") not in (pid, None):
                return
            if t == "progress":
                prog["step"]   = v.get("value", prog["step"])
                prog["total"]  = v.get("max",   prog["total"])
                prog["status"] = "running"
            elif t == "execution_start":
                prog["status"] = "running"
            elif t in ("execution_success", "execution_error", "execution_interrupted"):
                prog["status"] = "done"
                _comfy_active  = False
                ws.close()
        except Exception:
            pass
    _ws.WebSocketApp(
        "ws://localhost:8188/ws?clientId=" + client_id,
        on_message=on_msg,
        on_error=lambda ws, e: None,
        on_close=lambda ws, *a: None,
    ).run_forever(ping_timeout=300)
    _comfy_active = False  # ensure flag cleared if WS closes without completion event
    # Free ComfyUI model weights from RAM after inference completes.
    # Keeps DreamShaper (~2 GB) from sitting idle between requests.
    # _free_comfy() skips if a new job is already queued/running.
    threading.Thread(target=lambda: (time.sleep(5), _free_comfy()), daemon=True).start()


def _fetch_raw_from_history(pid):
    """Fetch the textless raw image bytes from ComfyUI history."""
    try:
        with urllib.request.urlopen(COMFY_URL + "/history/" + pid, timeout=5) as r:
            history = json.loads(r.read())
        if pid not in history:
            return None
        for _, nout in history[pid].get("outputs", {}).items():
            for img in nout.get("images", []):
                url = (COMFY_URL + "/view?filename=" + img["filename"]
                       + "&subfolder=" + img.get("subfolder", "") + "&type=output")
                with urllib.request.urlopen(url, timeout=10) as r:
                    return r.read()
    except Exception:
        pass
    return None


# ── FLASK ROUTES ─────────────────────────────────────────────────

@app.route("/")
def index():
    return HTML, 200, {"Content-Type": "text/html; charset=utf-8"}


@app.route("/models")
def models():
    try:
        with urllib.request.urlopen(OLLAMA_URL + "/api/tags", timeout=5) as r:
            data = json.loads(r.read())
        result = [{"id": m["name"], "name": m["name"]} for m in data.get("models", [])]
    except Exception:
        result = []
    return jsonify({"models": result})


@app.route("/suggest", methods=["POST"])
def suggest():
    """Instant template suggestions — no AI wait."""
    data  = request.get_json() or {}
    topic = data.get("topic", "funny meme")
    style = data.get("style", "Any")
    image_prompt = _build_image_prompt(topic, style)
    suggestions = [
        {"top_text": "EXPECTATION",
         "bottom_text": _wrap_text("REALITY WITH " + topic, 8),
         "image_prompt": image_prompt},
        {"top_text": _wrap_text("ME THINKING ABOUT " + topic, 8),
         "bottom_text": "ALSO ME DOING NOTHING",
         "image_prompt": image_prompt},
        {"top_text": _wrap_text(topic, 6),
         "bottom_text": "EVERY SINGLE TIME",
         "image_prompt": image_prompt},
    ]
    return jsonify({"suggestions": suggestions, "image_prompt": image_prompt})


def _comfy_busy():
    """Return True if ComfyUI has a job actively running or queued.
    Uses _comfy_active flag to cover the race window between _submit_comfy()
    returning and the job appearing in ComfyUI's /queue API."""
    global _comfy_active
    if _comfy_active:
        return True
    try:
        with urllib.request.urlopen(COMFY_URL + "/queue", timeout=3) as r:
            q = json.loads(r.read())
        return bool(q.get("queue_running") or q.get("queue_pending"))
    except Exception:
        return False


@app.route("/suggest/ai", methods=["POST"])
def suggest_ai():
    """AI-powered caption generation. Image prompt is always textless."""
    global _llm_active
    data  = request.get_json() or {}
    topic = data.get("topic", "funny meme")
    style = data.get("style", "Any")
    model = data.get("model", "") or "llama3.2:1b"
    # Set _llm_active=True HERE — before any I/O — so /generate's wait loop sees it
    # immediately on arrival, closing the race window where /generate could check the
    # flag before this thread even parses the request body.
    _SMALL = {"llama3.2:1b", "llama3.2:1b-instruct-q8_0", "llama3.2:3b"}
    is_large_model = model not in _SMALL
    if is_large_model:
        _llm_active = True
    try:
        if _comfy_busy():
            return jsonify({"error": "Image generation in progress — wait for it to finish before requesting new captions"}), 503
        _free_comfy()   # release ComfyUI model weights before loading LLM
        image_prompt = _build_image_prompt(topic, style)
        caption_data = _call_llm_captions(topic, style, model)
        if not caption_data:
            return jsonify({"error": "LLM did not return valid captions"}), 500
        return jsonify({
            "top_text":     caption_data["top_text"],
            "bottom_text":  caption_data["bottom_text"],
            "alternatives": caption_data["alternatives"],
            "image_prompt": image_prompt,
        })
    finally:
        if is_large_model:
            _llm_active = False


@app.route("/generate", methods=["POST"])
def generate():
    """
    Submit a textless image job + store captions for overlay.
    Body: {image_prompt, top_text, bottom_text}
    Returns: {prompt_id}
    """
    data         = request.get_json() or {}
    model        = data.get("model", "") or "llama3.2:1b"
    image_prompt = (data.get("image_prompt") or
                    _build_image_prompt(data.get("topic", "internet humor"),
                                        data.get("style", "Any")))
    top_text     = _wrap_text(data.get("top_text",    ""), 8)
    bottom_text  = _wrap_text(data.get("bottom_text", ""), 8)
    global _comfy_active
    # Wait for any in-progress LLM call to finish (max 3 min) before touching memory.
    # getSuggestions() fires /suggest/ai without await — user can click a template card
    # immediately, causing /generate to race with an LLM that is still loading.
    deadline = time.time() + 180
    while _llm_active and time.time() < deadline:
        time.sleep(0.5)
    # Kill the Ollama runner subprocess unconditionally — the only reliable way to
    # free its RAM before ComfyUI loads. We always kill regardless of model size
    # because the *previous* LLM call (e.g. from /suggest/ai or /captions/regen)
    # may have used a large model even if this /generate request uses a small one.
    _kill_ollama_runner()
    # Explicitly drop page cache so kernel reclaims any remaining LLM pages
    try:
        with open("/proc/sys/vm/drop_caches", "w") as _f:
            _f.write("1\n")
    except Exception:
        pass
    _comfy_active = True   # flag set before submission to close the race window
    try:
        pid, client_id = _submit_comfy(image_prompt)
    except urllib.error.URLError as e:
        _comfy_active = False
        return jsonify({"error": "ComfyUI unavailable: " + str(e)}), 503
    except Exception as e:
        _comfy_active = False
        return jsonify({"error": str(e)}), 500
    _job_captions[pid] = (top_text, bottom_text)
    _job_progress[pid] = {"step": 0, "total": 6, "status": "queued"}
    threading.Thread(target=_track_ws_progress, args=(pid, client_id), daemon=True).start()
    return jsonify({"prompt_id": pid})


@app.route("/captions/regen", methods=["POST"])
def captions_regen():
    """
    Regenerate captions for an already-generated image (no new ComfyUI job).
    Body: {prompt_id, topic, style, model}  OR  {prompt_id, top_text, bottom_text}
    Returns: {meme_b64, caption: {top_text, bottom_text}}
    """
    global _llm_active
    data = request.get_json() or {}
    pid  = data.get("prompt_id", "")
    raw  = _raw_images.get(pid)
    if not raw:
        return jsonify({"error": "Image not found -- generate an image first"}), 404
    if data.get("top_text") and data.get("bottom_text"):
        top    = _wrap_text(data["top_text"])
        bottom = _wrap_text(data["bottom_text"])
    else:
        topic  = data.get("topic", "funny meme")
        style  = data.get("style", "Any")
        model  = data.get("model") or "llama3.2:1b"
        _SMALL = {"llama3.2:1b", "llama3.2:1b-instruct-q8_0", "llama3.2:3b"}
        is_large_model = model not in _SMALL
        # Set _llm_active=True HERE before checking _comfy_busy() — same pattern as
        # suggest_ai(). This closes the race window where /generate could slip through
        # between the _comfy_busy() check and _call_llm_captions() setting the flag.
        if is_large_model:
            _llm_active = True
        try:
            if _comfy_busy():
                return jsonify({"error": "Image generation in progress — wait for it to finish"}), 503
            _free_comfy()
            result = _call_llm_captions(topic, style, model)
        finally:
            if is_large_model:
                _llm_active = False
        if not result:
            return jsonify({"error": "LLM caption generation failed"}), 500
        top    = result["top_text"]
        bottom = result["bottom_text"]
    meme_bytes = apply_meme_text(raw, top, bottom)
    _job_captions[pid] = (top, bottom)
    return jsonify({
        "meme_b64": base64.b64encode(meme_bytes).decode(),
        "caption":  {"top_text": top, "bottom_text": bottom},
    })


@app.route("/progress/<pid>")
def progress(pid):
    """Poll job status. On completion stores raw image and returns overlaid meme."""
    # Already have the raw image cached
    if pid in _raw_images:
        raw   = _raw_images[pid]
        caps  = _job_captions.get(pid, ("", ""))
        final = apply_meme_text(raw, caps[0], caps[1])
        return jsonify({
            "status":    "done",
            "image_b64": base64.b64encode(final).decode(),
            "caption":   {"top_text": caps[0], "bottom_text": caps[1]},
            "prompt_id": pid,
        })
    try:
        with urllib.request.urlopen(COMFY_URL + "/history/" + pid, timeout=5) as r:
            history = json.loads(r.read())
        if pid in history:
            raw = _fetch_raw_from_history(pid)
            if raw:
                _raw_images[pid] = raw
                caps  = _job_captions.get(pid, ("", ""))
                final = apply_meme_text(raw, caps[0], caps[1])
                return jsonify({
                    "status":    "done",
                    "image_b64": base64.b64encode(final).decode(),
                    "caption":   {"top_text": caps[0], "bottom_text": caps[1]},
                    "prompt_id": pid,
                })
            return jsonify({"status": "error", "error": "No image in ComfyUI output"})
        with urllib.request.urlopen(COMFY_URL + "/queue", timeout=5) as r:
            queue = json.loads(r.read())
        running = [item[1] for item in queue.get("queue_running", [])]
        pending = [item[1] for item in queue.get("queue_pending", [])]
        prog    = _job_progress.get(pid, {})
        step    = prog.get("step", 0)
        total   = prog.get("total", 20)
        pct     = int(step / total * 100) if total else 0
        if pid in running:
            return jsonify({"status": "running", "step": step, "total": total, "pct": pct})
        if pid in pending:
            return jsonify({"status": "queued", "position": pending.index(pid) + 1, "pct": 0})
        return jsonify({"status": "queued"})
    except Exception as e:
        return jsonify({"status": "queued", "error": str(e)})


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=8189, debug=False)'''

            lines += [
                "# Install ComfyUI (Stable Diffusion image generation)",
                'llm_stage engine-install "Installing ComfyUI, Ollama and the Meme Maker app"',
                "echo 'Installing ComfyUI and dependencies for Meme Maker...'",
                "apt-get update -qq",
                "DEBIAN_FRONTEND=noninteractive apt-get install -y python3-pip python3-venv git wget",
                "",
                "# Clone ComfyUI",
                COMFYUI_CLONE,
                "",
                "# Create venv",
                "python3 -m venv /opt/comfyui-env",
                "/opt/comfyui-env/bin/pip install --upgrade pip",
                "",
                f"echo 'Installing PyTorch from {torch_index}...'",
                f"/opt/comfyui-env/bin/pip install torch torchvision torchaudio --index-url {torch_index}",
                "",
                "/opt/comfyui-env/bin/pip install -r /opt/comfyui/requirements.txt",
                "",
                "# Download DreamShaper 8 checkpoint",
                "echo 'Downloading DreamShaper 8...'",
                "mkdir -p /opt/comfyui/models/checkpoints",
                f"download_verified {dreamshaper_url} /opt/comfyui/models/checkpoints/DreamShaper_8_pruned.safetensors {dreamshaper_sha256}",
                "",
                "# Write comfy.settings.json to suppress Missing Models dialog",
                "mkdir -p /opt/comfyui/user/default",
                'echo \'{"Comfy.InstalledVersion": "0.0.0", "Comfy.TutorialCompleted": true, "Comfy.Workflow.ShowMissingModelsWarning": false}\' > /opt/comfyui/user/default/comfy.settings.json',
                "",
                "# Write CPU wrapper (disables MKL/oneDNN — needed on KVM CPUs without AVX)",
                "cat > /opt/comfyui/run_cpu.py << 'RUN_CPU_EOF'",
                "import torch",
                "torch.backends.mkldnn.enabled = False",
                "import runpy, sys",
                'sys.argv[0] = "/opt/comfyui/main.py"',
                'runpy.run_path("/opt/comfyui/main.py", run_name="__main__")',
                "RUN_CPU_EOF",
                "",
                "# Create ComfyUI systemd service",
                "cat > /etc/systemd/system/comfyui.service << 'COMFY_MEME_SERVICE_EOF'",
                "[Unit]",
                "Description=ComfyUI for Meme Maker",
                "After=network.target",
                "",
                "[Service]",
                "Type=simple",
                "User=root",
                "WorkingDirectory=/opt/comfyui",
                "Environment=PYTHONUNBUFFERED=1",
                f"ExecStart=/opt/comfyui-env/bin/python /opt/comfyui/run_cpu.py {comfyui_args}",
                "Restart=on-failure",
                "RestartSec=10",
                "StandardOutput=journal",
                "StandardError=journal",
                "",
                "[Install]",
                "WantedBy=multi-user.target",
                "COMFY_MEME_SERVICE_EOF",
                "",
                "systemctl daemon-reload",
                "systemctl enable comfyui",
                "systemctl start comfyui",
                "",
                "# Install Ollama and pull caption models",
                "# IMPORTANT: only pull models <=2GB. Models >=4GB allocate that much",
                "# anonymous RAM (mmap disabled by default in Ollama), which can trigger",
                "# host-level OOM on overcommitted Proxmox nodes and kill the QEMU process.",
                "echo 'Installing Ollama for meme caption suggestions...'",
                OLLAMA_INSTALL,
                "systemctl enable ollama",
                "systemctl start ollama",
                "# Wait for Ollama daemon",
                "for i in $(seq 1 30); do",
                "  ollama list >/dev/null 2>&1 && break",
                "  sleep 2",
                "done",
                "# qwen2.5:3b (~1.9GB) — best caption quality that's safe for this host",
                "OLLAMA_MODELS=/usr/share/ollama/.ollama/models ollama pull qwen2.5:3b",
                "# llama3.2:1b (~1.2GB) — fast fallback model",
                "OLLAMA_MODELS=/usr/share/ollama/.ollama/models ollama pull llama3.2:1b",
                "",
                "# Install Flask + Pillow in own venv (avoids Ubuntu 24.04 externally-managed-environment error)",
                "python3 -m venv /opt/meme-app-env",
                "# Pillow >= 13.0.0: every earlier release has critical image-decoder advisories",
                "/opt/meme-app-env/bin/pip install flask 'Pillow>=13.0.0' --quiet",
                "",
                "# Write meme Flask app",
                "mkdir -p /opt/meme-app",
                "cat > /opt/meme-app/app.py << 'MEME_APP_EOF'",
            ] + meme_app_src.splitlines() + [
                "MEME_APP_EOF",
                "",
                "# Create meme-app systemd service",
                "cat > /etc/systemd/system/meme-app.service << 'MEME_SVC_EOF'",
                "[Unit]",
                "Description=Meme Maker Web App",
                "After=network.target comfyui.service ollama.service",
                "Wants=comfyui.service ollama.service",
                "",
                "[Service]",
                "Type=simple",
                "User=root",
                "WorkingDirectory=/opt/meme-app",
                "ExecStart=/opt/meme-app-env/bin/python /opt/meme-app/app.py",
                "Restart=on-failure",
                "RestartSec=10",
                "StandardOutput=journal",
                "StandardError=journal",
                "",
                "[Install]",
                "WantedBy=multi-user.target",
                "MEME_SVC_EOF",
                "",
                "systemctl daemon-reload",
                "systemctl enable meme-app",
                "systemctl start meme-app",
                'echo "Meme Maker services started"',
                'echo "  Meme UI  : http://$(hostname -I | awk \'{print $1}\'):8189"',
                'echo "  ComfyUI  : http://$(hostname -I | awk \'{print $1}\'):8188"',
                "",
            ]

        # Web UI installation. Open WebUI talks to Ollama natively and to the
        # other text engines through their OpenAI-compatible /v1 endpoint.
        api_port = engine_api_port(engine)
        if ui_type == "open-webui" and api_port:
            if engine == "ollama":
                backend_env = [f"  -e OLLAMA_BASE_URL=http://127.0.0.1:{api_port} \\"]
            else:
                backend_env = [
                    "  -e ENABLE_OLLAMA_API=false \\",
                    f"  -e OPENAI_API_BASE_URL=http://127.0.0.1:{api_port}/v1 \\",
                    "  -e OPENAI_API_KEY=none \\",
                ]
            lines += [
                'llm_stage web-ui "Installing Open WebUI"',
                "ensure_docker",
                "",
                "# Deploy Open WebUI",
                "echo 'Starting Open WebUI on port 3000...'",
                "docker rm -f open-webui >/dev/null 2>&1 || echo 'no previous open-webui container'",
                "docker run -d \\",
                "  --name open-webui \\",
                "  --network=host \\",
                "  -v open-webui:/app/backend/data \\",
            ] + backend_env + [
                "  -e PORT=3000 \\",
                "  --restart always \\",
                f"  {OPEN_WEBUI_IMAGE}",
                "if wait_http http://127.0.0.1:3000/health 600; then",
                '  echo "Open WebUI deployed!"',
                "else",
                '  llm_warn "Open WebUI did not answer on port 3000 within 10 minutes; check docker logs open-webui"',
                "fi",
                "",
            ]

        lines += [
            'echo "=== LLM Setup Complete: $(date) ==="',
            'echo "--- Access URLs ---"',
        ]

        if ui_type == "open-webui" and api_port:
            lines.append(
                "echo \"  Web UI  : http://$(hostname -I | awk '{print $1}'):3000\""
            )
        if engine == "ollama":
            lines.append(
                "echo \"  API     : http://$(hostname -I | awk '{print $1}'):11434\""
            )
        elif engine in ("vllm", "localai", "llama.cpp"):
            lines.append(
                f"echo \"  API     : http://$(hostname -I | awk '{{print $1}}'):{api_port}  (OpenAI-compatible)\""
            )
        elif engine == "stable-diffusion":
            lines.append(
                "echo \"  ComfyUI : http://$(hostname -I | awk '{print $1}'):8188\""
            )
        elif engine == "meme-maker":
            lines.append(
                "echo \"  Meme UI : http://$(hostname -I | awk '{print $1}'):8189\""
            )
            lines.append(
                "echo \"  ComfyUI : http://$(hostname -I | awk '{print $1}'):8188\""
            )

        lines += [
            "LLM_STAGE=complete",
            'llm_status complete "Setup complete"',
        ]

        return "\n".join(lines) + "\n"

    @staticmethod
    def generate_cloud_init_config(
        engine: str,
        model: str,
        ui_type: str,
        gpu_enabled: bool,
        gpu_type: str,
    ) -> Dict[str, Any]:
        """Return a dict that is stored in VirtualMachine.cloud_init_config.

        The deployment service merges extra_packages, write_files, and
        extra_runcmd into the cloud-init user-data snippet.
        """
        # python3 runs the setup script's status reporter; gnupg checks the
        # fingerprints of the third-party apt signing keys.
        extra_packages: List[str] = ["curl", "ca-certificates", "python3", "gnupg"]

        if gpu_enabled and gpu_type in ("nvidia", "amd"):
            extra_packages.append("pciutils")
        if gpu_enabled and gpu_type == "nvidia":
            extra_packages.append("ubuntu-drivers-common")

        if engine == "vllm":
            extra_packages += ["python3-pip", "python3-venv"]
        elif engine == "stable-diffusion":
            extra_packages += ["python3-pip", "python3-venv", "git", "wget"]
        elif engine == "meme-maker":
            extra_packages += ["python3-pip", "python3-venv", "git", "wget"]

        script_content = LLMCloudInitService.generate_setup_script(
            engine=engine,
            model=model,
            ui_type=ui_type,
            gpu_enabled=gpu_enabled,
            gpu_type=gpu_type,
        )

        # Base64-encode the script to avoid YAML escaping issues
        encoded = base64.b64encode(script_content.encode()).decode()

        write_files = [
            {
                "path": "/opt/setup-llm.sh",
                "permissions": "0755",
                "encoding": "b64",
                "content": encoded,
            }
        ]

        # Run setup in background so cloud-init finishes quickly
        extra_runcmd = [
            "nohup bash /opt/setup-llm.sh > /var/log/llm-setup.log 2>&1 &"
        ]

        return {
            "extra_packages": extra_packages,
            "write_files": write_files,
            "extra_runcmd": extra_runcmd,
        }
