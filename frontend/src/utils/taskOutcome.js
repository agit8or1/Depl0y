// Outcome of a finished Proxmox-style task status ({status, exitstatus}).
// Proxmox reports status 'stopped' for every finished task; success or the
// error is in exitstatus ('OK', 'WARNINGS: n', or an error string). depl0y's
// own SSH apt jobs (upid 'depl0y-apt:...') answer in the same shape.
// Returns null while the task is still running.
export function taskOutcome(data) {
  const status = data?.status
  if (!status || status === 'running' || status === 'queued') return null
  return data.exitstatus || status
}
