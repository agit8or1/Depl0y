<template>
  <div class="power-cost-page">
    <!-- ── Header ─────────────────────────────────────────────────────────── -->
    <div class="page-header">
      <div class="page-header-left">
        <h2>Power &amp; Energy Cost</h2>
        <p class="text-muted text-sm">
          Current draw, energy and electricity cost per node. Measured figures come from BMC readings
          (iDRAC / iLO); the rest are estimated from each node's idle/load power profile and CPU use.
        </p>
      </div>
      <div class="page-header-right">
        <span v-if="data" class="text-xs text-muted">Updated {{ formatTime(data.generated_at) }}</span>
        <select v-model="hostId" class="form-control pc-select" aria-label="Host" @change="load">
          <option :value="null">All hosts</option>
          <option v-for="h in hosts" :key="h.id" :value="h.id">{{ h.name }}</option>
        </select>
        <select v-model.number="days" class="form-control pc-select" aria-label="History window" @change="load">
          <option v-for="d in windowOptions" :key="d" :value="d">Last {{ d }} {{ d === 1 ? 'day' : 'days' }}</option>
        </select>
        <button class="btn btn-outline btn-sm" @click="load" :disabled="loading">
          {{ loading ? 'Loading...' : 'Refresh' }}
        </button>
        <router-link v-if="isAdmin" to="/ai-reports/settings" class="btn btn-outline btn-sm">Rate &amp; profiles</router-link>
      </div>
    </div>

    <!-- ── Summary tiles ──────────────────────────────────────────────────── -->
    <div v-if="data" class="summary-tiles">
      <div class="pc-tile">
        <div class="pc-tile__value">{{ fmtW(totals.current_watts) }}</div>
        <div class="pc-tile__label">Current draw</div>
        <div class="pc-tile__sub">{{ totals.measured_current }} measured · {{ totals.estimated_current }} estimated</div>
      </div>
      <div class="pc-tile">
        <div class="pc-tile__value">{{ fmtKwh(totals.kwh_per_day) }}</div>
        <div class="pc-tile__label">kWh / day</div>
        <div class="pc-tile__sub">{{ totals.measured_energy }} measured · {{ totals.estimated_energy }} estimated</div>
      </div>
      <div class="pc-tile pc-tile--accent">
        <div class="pc-tile__value">{{ money(totals.cost_per_day) }}</div>
        <div class="pc-tile__label">Cost / day</div>
      </div>
      <div class="pc-tile pc-tile--accent">
        <div class="pc-tile__value">{{ money(totals.cost_per_month) }}</div>
        <div class="pc-tile__label">Cost / month</div>
        <div class="pc-tile__sub">{{ fmtKwh(totals.kwh_per_month) }} kWh</div>
      </div>
      <div class="pc-tile">
        <div class="pc-tile__value">{{ money(totals.cost_per_year) }}</div>
        <div class="pc-tile__label">Cost / year</div>
      </div>
      <div class="pc-tile">
        <div class="pc-tile__value">{{ rateLabel }}</div>
        <div class="pc-tile__label">Rate per kWh</div>
      </div>
    </div>

    <!-- ── States ─────────────────────────────────────────────────────────── -->
    <div v-if="loading && !data" class="loading-state">
      <div class="spinner"></div>
      <div>Loading power figures...</div>
    </div>
    <div v-else-if="error" class="empty-state">
      <div class="empty-title">Failed to load power figures</div>
      <div class="text-muted">{{ error }}</div>
    </div>
    <div v-else-if="data && rows.length === 0" class="empty-state">
      <div class="empty-title">No nodes</div>
      <div class="text-muted">Add a Proxmox host, or configure iDRAC / iLO on a node to measure its power draw.</div>
    </div>

    <!-- ── Table ──────────────────────────────────────────────────────────── -->
    <div v-else-if="data" class="pc-table-wrap">
      <table class="pc-table">
        <thead>
          <tr>
            <th>Node</th>
            <th>Host</th>
            <th class="num">Current</th>
            <th class="num">Average ({{ data.window_days }}d)</th>
            <th>Energy source</th>
            <th class="num">kWh / day</th>
            <th class="num">kWh / month</th>
            <th class="num">Cost / day</th>
            <th class="num">Cost / month</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="r in rows" :key="r.bmc_key || ('n' + r.node_id)">
            <td>
              <div class="pc-node">{{ r.node_name }}</div>
              <div class="text-xs text-muted">
                <span v-if="r.kind !== 'pve_node'" class="kind-chip">{{ kindLabel(r.kind) }}</span>
                <span v-if="r.power_state">Power {{ r.power_state }}</span>
                <span v-else-if="r.status">{{ r.status }}</span>
              </div>
            </td>
            <td>{{ r.host_name || '—' }}</td>
            <td class="num">
              <template v-if="r.current_watts != null">
                {{ fmtW(r.current_watts) }}
                <span :class="['src-chip', `src-chip--${r.current_source}`]" :title="basisText(r.current_basis, r)">{{ r.current_source }}</span>
              </template>
              <span v-else class="text-muted">—</span>
            </td>
            <td class="num">{{ fmtW(r.avg_watts) }}</td>
            <td>
              <span :class="['src-chip', `src-chip--${r.energy_source}`]" :title="basisText(r.energy_basis, r)">{{ r.energy_source }}</span>
              <span class="text-xs text-muted basis">{{ basisText(r.energy_basis, r) }}</span>
            </td>
            <td class="num">{{ fmtKwh(r.kwh_per_day) }}</td>
            <td class="num">{{ fmtKwh(r.kwh_per_month) }}</td>
            <td class="num">{{ money(r.cost_per_day) }}</td>
            <td class="num">{{ money(r.cost_per_month) }}</td>
          </tr>
        </tbody>
        <tfoot>
          <tr>
            <td colspan="2">Total ({{ rows.length }})</td>
            <td class="num">{{ fmtW(totals.current_watts) }}</td>
            <td class="num">{{ fmtW(totals.avg_watts) }}</td>
            <td></td>
            <td class="num">{{ fmtKwh(totals.kwh_per_day) }}</td>
            <td class="num">{{ fmtKwh(totals.kwh_per_month) }}</td>
            <td class="num">{{ money(totals.cost_per_day) }}</td>
            <td class="num">{{ money(totals.cost_per_month) }}</td>
          </tr>
        </tfoot>
      </table>
    </div>

    <p v-if="data" class="text-xs text-muted pc-footnote">
      <strong>Measured</strong> energy is the time-weighted average of BMC power readings over the selected window
      (needs at least {{ data.min_measured_hours }} h of readings; gaps over 15 min are skipped, not interpolated).
      <strong>Estimated</strong> figures interpolate between the node's idle and load watts on CPU utilisation.
      A month is {{ data.days_per_month }} days. A host-level BMC is used for a node only when that host has a single node.
    </p>
  </div>
</template>

<script>
import { ref, computed, onMounted } from 'vue'
import { useAuthStore } from '@/store/auth'
import api from '@/services/api'

const BASIS_TEXT = {
  bmc_live: 'Live BMC reading',
  bmc_history: 'BMC readings history',
  cpu_now: 'Profile × current CPU',
  cpu_history: 'Profile × CPU history',
  offline: 'Node offline (0 W assumed)',
}

export default {
  name: 'PowerCost',
  setup() {
    const auth = useAuthStore()
    const isAdmin = computed(() => auth.isAdmin)

    const data = ref(null)
    const loading = ref(false)
    const error = ref(null)
    const hosts = ref([])
    const hostId = ref(null)
    const days = ref(30)
    const windowOptions = [1, 7, 30, 90, 120]

    const rows = computed(() => data.value?.nodes || [])
    const totals = computed(() => data.value?.totals || {})

    async function load() {
      loading.value = true
      error.value = null
      try {
        const params = { days: days.value }
        if (hostId.value != null) params.host_id = hostId.value
        const res = await api.powerCost.getSummary(params)
        data.value = res.data
      } catch (e) {
        error.value = e?.response?.data?.detail || e.message || 'Unknown error'
      } finally {
        loading.value = false
      }
    }

    async function loadHosts() {
      try {
        const res = await api.proxmox.listHosts()
        hosts.value = Array.isArray(res.data) ? res.data : []
      } catch {
        hosts.value = []
      }
    }

    const money = (v) => {
      if (v == null) return '—'
      const cur = data.value?.currency || 'USD'
      try {
        return new Intl.NumberFormat(undefined, { style: 'currency', currency: cur, maximumFractionDigits: 2 }).format(v)
      } catch {
        return `${Number(v).toFixed(2)} ${cur}`
      }
    }
    const rateLabel = computed(() => {
      if (!data.value) return '—'
      const cur = data.value.currency || 'USD'
      try {
        return new Intl.NumberFormat(undefined, { style: 'currency', currency: cur, maximumFractionDigits: 4 }).format(data.value.rate_per_kwh)
      } catch {
        return `${data.value.rate_per_kwh} ${cur}`
      }
    })
    const fmtW = (v) => (v == null ? '—' : `${Math.round(v).toLocaleString()} W`)
    const fmtKwh = (v) => (v == null ? '—' : Number(v).toLocaleString(undefined, { maximumFractionDigits: v < 10 ? 2 : 1 }))
    const formatTime = (iso) => {
      try { return new Date(iso).toLocaleTimeString() } catch { return iso }
    }
    const kindLabel = (k) => ({ pbs: 'PBS', standalone: 'Standalone BMC' })[k] || k
    const basisText = (b, r) => {
      const t = BASIS_TEXT[b] || ''
      if (b === 'bmc_history' && r) return `${t} (${r.measured_hours} h, ${r.coverage_pct}% of window)`
      if ((b === 'cpu_now' || b === 'cpu_history') && r && r.idle_watts != null) {
        return `${t} (${r.idle_watts}–${r.load_watts} W, ${r.profile_source} profile)`
      }
      return t
    }

    onMounted(() => {
      loadHosts()
      load()
    })

    return {
      isAdmin, data, loading, error, hosts, hostId, days, windowOptions, rows, totals,
      load, money, rateLabel, fmtW, fmtKwh, formatTime, kindLabel, basisText,
    }
  },
}
</script>

<style scoped>
.power-cost-page {
  padding: 1rem;
  color: var(--text-primary);
}

.page-header {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 1rem;
  margin-bottom: 1rem;
  flex-wrap: wrap;
}
.page-header-left { max-width: 46rem; }
.page-header-left h2 { margin: 0 0 0.25rem 0; }
.page-header-right { display: flex; gap: 0.5rem; align-items: center; flex-wrap: wrap; }
.pc-select { width: auto; min-width: 8rem; padding-top: 0.3rem; padding-bottom: 0.3rem; font-size: 0.85rem; }

/* ── Tiles ── */
.summary-tiles {
  display: flex;
  flex-wrap: wrap;
  gap: 0.5rem;
  margin-bottom: 1rem;
}
.pc-tile {
  min-width: 130px;
  padding: 0.55rem 0.9rem;
  background: var(--bg-card, var(--surface));
  border: 1px solid var(--border-color);
  border-radius: 0.4rem;
  display: flex;
  flex-direction: column;
  align-items: center;
}
.pc-tile__value {
  font-size: 1.4rem;
  font-weight: 700;
  line-height: 1.15;
  color: var(--text-primary);
  font-variant-numeric: tabular-nums;
}
.pc-tile__label {
  font-size: 0.65rem;
  text-transform: uppercase;
  letter-spacing: 0.05em;
  color: var(--text-secondary);
  margin-top: 0.15rem;
}
.pc-tile__sub { font-size: 0.68rem; color: var(--text-muted, var(--text-secondary)); margin-top: 0.1rem; }
.pc-tile--accent { border-color: var(--primary-color); }
.pc-tile--accent .pc-tile__value { color: var(--primary-color); }

/* ── Table ── */
.pc-table-wrap {
  background: var(--bg-card, var(--surface));
  border: 1px solid var(--border-color);
  border-radius: 0.5rem;
  overflow-x: auto;
}
.pc-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 0.85rem;
}
.pc-table thead th {
  text-align: left;
  font-size: 0.7rem;
  font-weight: 600;
  text-transform: uppercase;
  letter-spacing: 0.04em;
  color: var(--text-secondary);
  padding: 0.5rem 0.75rem;
  border-bottom: 1px solid var(--border-color);
  background: var(--surface, transparent);
  white-space: nowrap;
}
.pc-table tbody td,
.pc-table tfoot td {
  padding: 0.55rem 0.75rem;
  border-bottom: 1px solid var(--border-color);
  vertical-align: top;
}
.pc-table tfoot td {
  font-weight: 600;
  border-bottom: none;
  border-top: 2px solid var(--border-color);
}
.pc-table .num { text-align: right; white-space: nowrap; font-variant-numeric: tabular-nums; }
.pc-node { font-weight: 600; }
.basis { display: block; margin-top: 0.15rem; }

.src-chip {
  display: inline-block;
  font-size: 0.65rem;
  font-weight: 600;
  text-transform: uppercase;
  letter-spacing: 0.03em;
  padding: 0.05rem 0.4rem;
  border-radius: 999px;
  margin-left: 0.3rem;
  border: 1px solid var(--border-color);
  color: var(--text-secondary);
  background: var(--surface);
}
td:not(.num) > .src-chip:first-child { margin-left: 0; }
.src-chip--measured { color: var(--secondary-color); border-color: var(--secondary-color); }
.src-chip--estimated { color: var(--warning-color); border-color: var(--warning-color); }
.kind-chip {
  display: inline-block;
  font-size: 0.65rem;
  padding: 0 0.35rem;
  margin-right: 0.3rem;
  border-radius: 0.25rem;
  border: 1px solid var(--border-color);
}

.pc-footnote { margin-top: 0.75rem; max-width: 60rem; line-height: 1.5; }
.text-muted { color: var(--text-secondary); }
.text-xs { font-size: 0.75rem; }
.text-sm { font-size: 0.85rem; }

.loading-state, .empty-state {
  padding: 2rem;
  text-align: center;
  color: var(--text-secondary);
  background: var(--bg-card, var(--surface));
  border: 1px solid var(--border-color);
  border-radius: 0.5rem;
}
.empty-title { font-weight: 600; color: var(--text-primary); margin-bottom: 0.3rem; }
.spinner {
  width: 1.5rem;
  height: 1.5rem;
  margin: 0 auto 0.5rem;
  border: 2px solid var(--border-color);
  border-top-color: var(--text-primary);
  border-radius: 50%;
  animation: pc-spin 0.8s linear infinite;
}
@keyframes pc-spin { to { transform: rotate(360deg); } }

@media (max-width: 640px) {
  .page-header-right { width: 100%; }
}
</style>
