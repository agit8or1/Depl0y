// LLM deploy wizard: only engine / GPU / UI / OS combinations the backend can
// deploy are offered. Run with `npm test`.
import { test } from 'node:test'
import assert from 'node:assert/strict'
import {
  allowedGpuTypes, allowedOsOptions, allowedUiOptions, cpuSupported, engineInfo,
  reconcileForm, selectionProblem, uiPort,
} from '../src/utils/llmCompat.js'

const catalog = {
  engines: [
    { id: 'ollama', name: 'Ollama', gpu_types: ['nvidia', 'amd'], cpu_supported: true,
      ui_types: ['open-webui', 'api-only'], os_variants: ['ubuntu2404', 'ubuntu2204'], api_port: 11434 },
    { id: 'llama.cpp', name: 'llama.cpp', gpu_types: ['nvidia', 'amd'], cpu_supported: true,
      ui_types: ['open-webui', 'api-only'], os_variants: ['ubuntu2404', 'ubuntu2204'], api_port: 8080 },
    { id: 'vllm', name: 'vLLM', gpu_types: ['nvidia'], cpu_supported: false,
      ui_types: ['open-webui', 'api-only'], os_variants: ['ubuntu2404'], api_port: 8000 },
    { id: 'stable-diffusion', name: 'SD', gpu_types: ['nvidia', 'amd'], cpu_supported: true,
      ui_types: ['comfyui', 'api-only'], os_variants: ['ubuntu2404', 'ubuntu2204'], api_port: 8188 },
  ],
  models: {
    'llama.cpp': [{ id: 'mistral-7b-instruct' }],
    vllm: [{ id: 'qwen2.5:7b' }],
  },
  ui_options: [
    { id: 'open-webui', port: 3000 }, { id: 'api-only', port: 11434 }, { id: 'comfyui', port: 8188 },
  ],
  os_options: [{ id: 'ubuntu2404', name: 'Ubuntu 24.04' }, { id: 'ubuntu2204', name: 'Ubuntu 22.04' }],
}

const form = (over) => ({
  engine: 'llama.cpp', model: 'mistral-7b-instruct', ui_type: 'open-webui', os_variant: 'ubuntu2404',
  gpu_enabled: false, gpu_type: null, gpu_device_id: null, ...over,
})

test('engine capabilities come from the catalogue', () => {
  const vllm = engineInfo(catalog, 'vllm')
  assert.deepEqual(allowedGpuTypes(vllm), ['nvidia'])
  assert.equal(cpuSupported(vllm), false)
  assert.deepEqual(allowedOsOptions(catalog, vllm).map(o => o.id), ['ubuntu2404'])
  assert.deepEqual(
    allowedUiOptions(catalog, engineInfo(catalog, 'stable-diffusion')).map(u => u.id),
    ['comfyui', 'api-only'],
  )
})

test('"API only" shows the engine port', () => {
  assert.equal(uiPort({ id: 'api-only', port: 11434 }, engineInfo(catalog, 'llama.cpp')), 8080)
  assert.equal(uiPort({ id: 'open-webui', port: 3000 }, engineInfo(catalog, 'llama.cpp')), 3000)
})

test('choosing vLLM forces an NVIDIA GPU and Ubuntu 24.04', () => {
  const f = form({ engine: 'vllm', model: 'qwen2.5:7b', gpu_enabled: false, os_variant: 'ubuntu2204' })
  const changes = reconcileForm(f, catalog)
  assert.equal(f.gpu_enabled, true)
  assert.equal(f.gpu_type, 'nvidia')
  assert.equal(f.os_variant, 'ubuntu2404')
  assert.ok(changes.length >= 2)
  const amd = form({ engine: 'vllm', model: 'qwen2.5:7b', gpu_enabled: true, gpu_type: 'amd', gpu_device_id: 'x' })
  reconcileForm(amd, catalog)
  assert.equal(amd.gpu_type, 'nvidia')
  assert.equal(amd.gpu_device_id, null)
})

test('an image engine cannot keep the Open WebUI choice', () => {
  const f = form({ engine: 'stable-diffusion', model: 'sd-v1.5', ui_type: 'open-webui' })
  reconcileForm(f, catalog)
  assert.equal(f.ui_type, 'comfyui')
})

test('selectionProblem blocks what the backend would reject', () => {
  assert.equal(selectionProblem(form(), catalog), null)
  assert.match(selectionProblem(form({ model: 'llama3.1:8b' }), catalog), /model/)
  assert.match(selectionProblem(form({ engine: 'vllm', model: 'qwen2.5:7b' }), catalog), /requires a GPU/)
  assert.match(selectionProblem(form({ gpu_enabled: true, gpu_type: 'nvidia' }), catalog), /GPU device/)
  assert.equal(
    selectionProblem(form({ gpu_enabled: true, gpu_type: 'amd', gpu_device_id: '0000:01:00.0' }), catalog),
    null,
  )
  assert.match(selectionProblem(form({ ui_type: 'comfyui' }), catalog), /interface/)
})
