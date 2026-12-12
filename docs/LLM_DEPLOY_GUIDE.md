# Deploy LLM Guide

Deploy a fully self-hosted AI inference server on your own Proxmox infrastructure — no cloud accounts, no usage fees, no data leaving your network.

---

## What Is It?

**Deploy LLM** provisions a complete VM running an open-source model. Pick the serving engine:

| Engine | Best For | API | GPU | OS |
|--------|----------|-----|-----|----|
| **Ollama** | Easy setup, wide model library | `/api/generate` (port 11434) | Optional (NVIDIA or AMD) | Ubuntu 22.04 / 24.04 |
| **llama.cpp** | High-performance C++ inference of a GGUF model | `llama-server`, OpenAI format (port 8080) | Optional (NVIDIA or AMD) | Ubuntu 22.04 / 24.04 |
| **vLLM** | OpenAI-compatible production API | OpenAI format (port 8000) | Required (NVIDIA) | Ubuntu 24.04 only |
| **LocalAI** | Drop-in OpenAI API replacement | OpenAI format (port 8080) | Optional (NVIDIA or AMD) | Ubuntu 22.04 / 24.04 |
| **Stable Diffusion (ComfyUI)** | AI image generation | ComfyUI web UI (port 8188) | Optional (strongly recommended) | Ubuntu 22.04 / 24.04 |

The wizard only offers combinations the backend can deploy: llama.cpp lists GGUF
models, vLLM lists Hugging Face models and needs an NVIDIA GPU and Ubuntu 24.04
(its current releases need Python 3.11+), and the image engines use ComfyUI
rather than Open WebUI. The API rejects any other combination.

---

## Choosing a model

The **Model Catalog** tab lists the open-weight models Depl0y can deploy, grouped
by category — Chat / General, Code, Vision, Reasoning and Embedding — and
filterable by download size (<2 GB, 2–8 GB, >8 GB). Each card gives the model's
parameter count, download size, context length and VRAM requirement, so you can
size the guest before committing to it. The catalogue (every tag checked against the
Ollama registry, December 2026) covers chat (Llama 3.2 1B/3B, Gemma 3 1B, Qwen 3
1.7B/8B, Qwen 2.5 3B, Granite 4.2 3B/8B, Phi-4 Mini, Ministral 3 8B, Gemma 4 12B),
coding (Qwen 2.5 Coder 1.5B/3B/7B, Qwen 3 Coder 30B), vision (Qwen 3 VL 2B/8B,
Moondream, Gemma 3 4B), reasoning (DeepSeek-R1 1.5B/8B, Qwen 3 4B, Phi-4 Mini
Reasoning, gpt-oss 20B) and embeddings (nomic-embed-text, EmbeddingGemma, Qwen 3
Embedding 0.6B, mxbai-embed-large, BGE-M3). Models of 2.5 GB or less are the
defaults; larger ones need a guest sized for them.

Selecting a model carries you into **Deploy New** with it pre-filled. Simple mode
(below) skips the catalogue and picks a model for you from the use case and
quality tier you choose. **Deployed Instances** tracks what you have already
stood up.

---

## Prerequisites

- Proxmox VE host configured in Depl0y
- Cloud images enabled (Settings → Cloud Image Setup) — LLM VMs use Ubuntu 24.04 cloud image
- Recommended: 16 GB+ RAM, 40+ GB disk, SSD storage pool
- For GPU: IOMMU enabled in BIOS and Proxmox; GPU in a separate IOMMU group

---

## Simple Mode (Recommended)

Answer 4 questions — Depl0y handles everything else.

**Step 1 — Use case:**
| Choice | What it does |
|--------|-------------|
| Chat & Q&A | Conversational assistant (Ollama) |
| Coding Helper | Code generation, review, debugging (Ollama) |
| Document Analysis | Summarise and query documents (Ollama) |
| Research & Reasoning | Multi-step analysis and reasoning (Ollama) |
| Humor & Memes | **AI image generation** — deploys Stable Diffusion via ComfyUI on port 8188 |

**Step 2 — Response/image quality:**

For text use cases (Chat, Coding, Docs, Reasoning):
| Tier | Models | RAM | Disk |
|------|--------|-----|------|
| Fast & Light | 1–3B parameter | 4–8 GB | 15–25 GB |
| Balanced | 7–8B parameter | 12–16 GB | 25–40 GB |
| High Quality | 14B+ parameter | 24+ GB | 50+ GB |

For Humor & Memes (Stable Diffusion):
| Tier | Model | RAM | Disk |
|------|-------|-----|------|
| Fast & Light | SD v1.5 | 8 GB | 30 GB |
| Balanced | DreamShaper 8 | 12 GB | 40 GB |
| High Quality | SDXL 1.0 | 24 GB | 60 GB |

**Step 3 — GPU:** Select None (CPU-only), NVIDIA, or AMD. A GPU is strongly recommended for Stable Diffusion (CPU generation is very slow). You then pick the GPU's PCI device on the Infrastructure step.

**Step 4 — Web UI:** For text use cases, choose Open WebUI (ChatGPT-like interface on port 3000) or API-only. For Humor & Memes, ComfyUI is automatically deployed on port 8188.

Depl0y then walks you through node/storage selection and credentials before deploying.

---

## Advanced Mode

Full control across 8 steps:

1. **Engine** — Ollama / llama.cpp / vLLM / LocalAI
2. **Model** — browse the catalog with per-model RAM, VRAM, and disk requirements
3. **Hardware profile** — CPU-only or GPU accelerated (5–20× faster inference)
4. **OS** — the Ubuntu releases the engine supports
5. **UI** — Open WebUI or API-only
6. **Infrastructure** — host, node, storage pool, network bridge, and — with GPU acceleration — the GPU's PCI device (requires IOMMU)
7. **Credentials & sizing** — VM name, IP, username, password, CPU/RAM/disk overrides
8. **Review & deploy**

---

## What Happens During Deployment

The VM is provisioned using cloud-init. With GPU acceleration the selected PCI
device is passed through (all functions, `pcie=1`, on a q35/UEFI VM) **before the
VM's first boot**, and Depl0y marks the deployment failed if the VM then does not
start (typically IOMMU or vfio problems on the node). After first boot, a
background script (`/opt/setup-llm.sh`) automatically:

1. Installs GPU drivers if enabled, after checking that the GPU is visible in the VM:
   - **NVIDIA** — Ubuntu's signed driver packages via `ubuntu-drivers install`
   - **AMD** — the `amdgpu-dkms` kernel driver (AMD driver release 30.30.4) and ROCm 7.2.4 from
     AMD's own apt repositories (`repo.radeon.com`), whose signing key is checked against its
     fingerprint before it is trusted. Ubuntu 22.04 and 24.04 are supported.

   If the new driver needs a reboot, the VM reboots once and setup resumes automatically.
2. Installs the selected inference engine, pinned to a tested release:
   - **Ollama** — the official installer from `ollama.com`, pinned to Ollama 0.40.22
   - **llama.cpp** — the prebuilt `llama-server` from release `b12977` (CPU, CUDA 12.8 or ROCm
     build), checked against the release's SHA-256 digest
   - **ComfyUI** (image generation) — `Comfy-Org/ComfyUI` at tag `v0.48.2`, with PyTorch from
     the CUDA 12.6, ROCm 7.2 or CPU wheel index; the Stable Diffusion checkpoint is pinned to a
     Hugging Face commit and checked against its SHA-256 (a mismatch stops the setup)
   - **LocalAI** — the `localai/localai:v4.12.1` image (CPU, `-gpu-nvidia-cuda-12` or
     `-gpu-hipblas`); with NVIDIA, the NVIDIA Container Toolkit 1.20.2
   - **vLLM** — `vllm==0.33.0` in a virtualenv
3. Downloads the selected model:
   - **Ollama** — `ollama pull`
   - **llama.cpp** — the model's GGUF file from Hugging Face, pinned to a repository commit and
     checked against its SHA-256 (e.g. `Qwen3-4B-Q4_K_M.gguf`; Qwen 3 4B/8B, gpt-oss 20B,
     Llama 3.1 8B and Mistral 7B are available)
   - **LocalAI** — the model's LocalAI gallery entry (e.g. `meta-llama-3.1-8b-instruct`), which
     LocalAI downloads and verifies on start
   - **vLLM** — the Hugging Face repository at a pinned commit (Meta's gated Llama repositories
     are replaced by their ungated, identical `unsloth/` mirrors and served under the Meta name)
4. Runs the engine as a systemd service (`llama-server`, `localai`, `vllm`; llama.cpp and vLLM run
   as their own unprivileged user with a sandboxed unit), waits for it to report healthy and sends
   one test chat request so a model that does not load is caught during setup
5. **Ollama only: auto-tunes thread count** — benchmarks 4–6 thread-count candidates via the Ollama API and bakes the winner into the model's Modelfile (`PARAMETER num_thread N`)
6. Optionally deploys Open WebUI (`v0.13.1`) via Docker, connected to Ollama or to the engine's
   OpenAI-compatible `/v1` endpoint
7. Logs all output to `/var/log/llm-setup.log`, and Ollama's tuning report to `/var/log/llm-tuning.log`

Setup takes **5–30 minutes** depending on model size and internet speed (vLLM and large models
longer). The script records its stage in `/var/lib/depl0y-llm/status.json`; the deployment
progress screen reads it through the QEMU guest agent and shows the current stage, a failure
(with the step that failed), a GPU-driver reboot, warnings, or completion.

---

## Access URLs

After deployment:

| Engine | URL |
|--------|-----|
| Ollama | `http://<vm-ip>:11434` |
| llama.cpp | `http://<vm-ip>:8080` (OpenAI-compatible) |
| vLLM | `http://<vm-ip>:8000` (OpenAI-compatible) |
| LocalAI | `http://<vm-ip>:8080` (OpenAI-compatible) |
| Open WebUI | `http://<vm-ip>:3000` |
| ComfyUI (Stable Diffusion) | `http://<vm-ip>:8188` |

The engine APIs listen on all interfaces and have no authentication. Keep LLM VMs on a trusted network or limit access with a firewall.

VMs deployed with Depl0y 2.2.118 or earlier run Ollama on `127.0.0.1` only. To open the API on such a VM, run `sudo sed -i '/^\[Service\]/a Environment="OLLAMA_HOST=0.0.0.0:11434"' /etc/systemd/system/ollama.service.d/override.conf && sudo systemctl daemon-reload && sudo systemctl restart ollama`.

---

## Using Open WebUI

Open WebUI provides a full ChatGPT-like interface connected directly to the VM's engine: Ollama
natively, llama.cpp / LocalAI / vLLM through their OpenAI-compatible `/v1` API.

1. Navigate to `http://<vm-ip>:3000`
2. Create an account (stored locally on the VM)
3. Select a model from the dropdown
4. Start chatting

---

## Using the Ollama API

```bash
# Basic completion
curl http://<vm-ip>:11434/api/generate \
  -d '{"model":"llama3.1:8b","prompt":"Hello!","stream":false}'

# Chat completion
curl http://<vm-ip>:11434/api/chat \
  -d '{"model":"llama3.1:8b","messages":[{"role":"user","content":"Hello!"}]}'
```

---

## Using llama.cpp / vLLM / LocalAI (OpenAI-compatible)

The model name is the catalogue id for llama.cpp (e.g. `llama-3.1-8b-instruct`, port 8080), the
gallery name for LocalAI (e.g. `meta-llama-3.1-8b-instruct`, port 8080) and the Hugging Face name
for vLLM (port 8000). `GET /v1/models` lists it.

```python
from openai import OpenAI

client = OpenAI(base_url="http://<vm-ip>:8000/v1", api_key="none")
response = client.chat.completions.create(
    model="meta-llama/Llama-3.1-8B-Instruct",
    messages=[{"role": "user", "content": "Hello!"}]
)
print(response.choices[0].message.content)
```

---

## Performance Notes

- **CPU inference**: Ollama auto-selects the best GGML CPU backend (AVX2, AVX-512, etc.) for your processor
- **Thread count**: Depl0y benchmarks and sets the optimal `num_thread` for your specific VM — more threads is not always better (56 threads on an 8B model is 3× slower than 12)
- **Flash attention**: enabled by default (`OLLAMA_FLASH_ATTENTION=1`) — reduces memory usage and improves throughput
- **Model keep-alive**: models stay loaded in RAM for 60 minutes between requests (no cold-start penalty on repeated use)
- **GPU acceleration**: NVIDIA/AMD passthrough gives 5–20× faster inference; requires IOMMU groups and a dedicated GPU

### Approximate throughput (CPU, llama3.1:8b, E5-2690 v4):
| Threads | tok/s |
|---------|-------|
| 56 (default, broken) | 1.4 |
| 14 | 4.1 |
| **12 (auto-tuned)** | **4.3** |
| 8 | 3.9 |

---

## Troubleshooting

**Setup still running after 30 minutes, or reported as failed**
```bash
ssh <username>@<vm-ip>
cat /var/lib/depl0y-llm/status.json   # stage, state and the failing step
tail -f /var/log/llm-setup.log
```
`/opt/setup-llm.sh` can be re-run as root after fixing the cause.

**llama.cpp / LocalAI / vLLM service problems**
```bash
sudo journalctl -u llama-server -n 50   # or: -u localai, -u vllm
curl http://localhost:8080/health       # llama.cpp; vLLM: :8000/health
```

**Model not loaded / slow first response**
- First request after idle triggers model load from disk (~30–60 s for 8B models)
- `OLLAMA_KEEP_ALIVE=60m` keeps it in RAM for 60 min after last use

**Check tuning results**
```bash
cat /var/log/llm-tuning.log
```

**Ollama service not starting**
```bash
sudo systemctl status ollama
sudo journalctl -u ollama -n 50
```

**GPU not detected**
- Verify IOMMU is enabled: `dmesg | grep -i iommu`
- Check the GPU is in its own IOMMU group in Proxmox
- Inside the VM: `lspci -nn | grep -Ei 'vga|3d|display'` should list the GPU
- NVIDIA: `nvidia-smi`; AMD: `/opt/rocm/bin/rocminfo` and `ls /dev/kfd`
- Setting `hostpciN` on a VM needs the Proxmox `root@pam` user (or a mapped PCI resource)

---

## Humor & Memes — Image Generation

The **Humor & Memes** use case deploys a Stable Diffusion image generation stack rather than a text LLM.

- **Engine:** ComfyUI on port 8188 — a powerful node-based image generation interface
- **Models:** SD v1.5, DreamShaper 8 (fine-tuned for creative images), or SDXL 1.0 (1024×1024 high-res)
- **Input:** Text prompts → generated images (JPEG/PNG)
- **GPU strongly recommended:** CPU inference works but is extremely slow (5–30 minutes per image). A GPU delivers images in seconds.
- **Model files** are downloaded from HuggingFace during first boot. If the download fails (network issues or model access), ComfyUI still starts — add model checkpoints manually to `/opt/comfyui/models/checkpoints/`

### Using ComfyUI

1. Navigate to `http://<vm-ip>:8188`
2. Load a workflow (File → Load Default or drag a JSON workflow)
3. Set your text prompt in the `CLIPTextEncode` node
4. Click **Queue Prompt** to generate an image

For meme generation, try prompts like:
```
funny meme image, surprised cat face, white text overlay, high contrast
```
