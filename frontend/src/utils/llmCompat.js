// Which engine / GPU / UI / OS combinations the LLM deploy backend can build.
// The rules come from the catalogue (GET /llm/catalog, engines[*]); the
// backend enforces the same rules in validate_llm_selection().

export function engineInfo(catalog, engineId) {
  return (catalog?.engines || []).find(e => e.id === engineId) || null
}

export function allowedGpuTypes(engine) {
  return engine?.gpu_types || ['nvidia', 'amd']
}

export function cpuSupported(engine) {
  return engine ? engine.cpu_supported !== false : true
}

export function allowedUiOptions(catalog, engine) {
  const all = catalog?.ui_options || []
  if (!engine?.ui_types) return all
  // In the engine's order: its first UI is the default when reconciling.
  return engine.ui_types.map(id => all.find(u => u.id === id)).filter(Boolean)
}

export function allowedOsOptions(catalog, engine) {
  const all = catalog?.os_options || []
  if (!engine?.os_variants) return all
  return all.filter(o => engine.os_variants.includes(o.id))
}

// Port a UI option is reached on: "API only" means the engine's own API port.
export function uiPort(ui, engine) {
  if (ui?.id === 'api-only' && engine?.api_port) return engine.api_port
  return ui?.port
}

// Bring a form back to a combination the selected engine supports.
// Returns a list of human-readable adjustments that were made.
export function reconcileForm(form, catalog) {
  const engine = engineInfo(catalog, form.engine)
  const changes = []
  if (!engine) return changes
  const gpuTypes = allowedGpuTypes(engine)
  if (!cpuSupported(engine) && !form.gpu_enabled) {
    form.gpu_enabled = true
    form.gpu_type = gpuTypes[0]
    form.gpu_device_id = null
    changes.push(`${engine.name} needs a GPU: switched to ${gpuTypes[0].toUpperCase()}`)
  }
  if (form.gpu_enabled && form.gpu_type && !gpuTypes.includes(form.gpu_type)) {
    form.gpu_type = gpuTypes[0]
    form.gpu_device_id = null
    changes.push(`${engine.name} supports ${gpuTypes.join('/').toUpperCase()} GPUs only`)
  }
  const uis = allowedUiOptions(catalog, engine)
  if (uis.length && !uis.some(u => u.id === form.ui_type)) {
    form.ui_type = uis[0].id
  }
  const oses = allowedOsOptions(catalog, engine)
  if (oses.length && !oses.some(o => o.id === form.os_variant)) {
    form.os_variant = oses[0].id
    changes.push(`${engine.name} runs on ${oses[0].name}`)
  }
  return changes
}

// Why the current form cannot be deployed (null when it can).
export function selectionProblem(form, catalog) {
  const engine = engineInfo(catalog, form.engine)
  if (!engine) return 'Choose an engine'
  if (!(catalog.models?.[form.engine] || []).some(m => m.id === form.model)) return 'Choose a model for this engine'
  if (!form.gpu_enabled && !cpuSupported(engine)) return `${engine.name} requires a GPU`
  if (form.gpu_enabled) {
    if (!allowedGpuTypes(engine).includes(form.gpu_type)) return `${engine.name} does not support this GPU type`
    if (!form.gpu_device_id) return 'Select the GPU device to pass through'
  }
  if (!allowedUiOptions(catalog, engine).some(u => u.id === form.ui_type)) return 'This interface is not available for the engine'
  if (!allowedOsOptions(catalog, engine).some(o => o.id === form.os_variant)) return 'This OS is not supported by the engine'
  return null
}
