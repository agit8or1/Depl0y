<template>
  <div class="ceph-manager">
    <div class="page-header">
      <div>
        <h1>Ceph Cluster Manager</h1>
        <p class="text-muted">Monitor and manage Ceph storage clusters across Proxmox hosts</p>
      </div>
      <div class="header-actions">
        <button @click="refreshAll" class="btn btn-secondary" :disabled="loading">
          {{ loading ? 'Refreshing…' : 'Refresh' }}
        </button>
      </div>
    </div>

    <!-- Host / Node selector -->
    <div class="card selector-card">
      <div class="selector-row">
        <div class="selector-item">
          <label class="form-label">Proxmox Host</label>
          <select v-model="selectedHostId" class="form-control" :disabled="loadingHosts" @change="onHostChange">
            <option value="">{{ loadingHosts ? 'Loading…' : 'Select a host…' }}</option>
            <option v-for="h in hosts" :key="h.id" :value="h.id">{{ h.name }} — {{ h.address }}</option>
          </select>
        </div>
        <div class="selector-item">
          <label class="form-label">Node</label>
          <select v-model="selectedNode" class="form-control" :disabled="!selectedHostId || loadingNodes" @change="onNodeChange">
            <option value="">{{ loadingNodes ? 'Loading…' : 'Select a node…' }}</option>
            <option v-for="n in nodes" :key="n.node" :value="n.node">{{ n.node }}</option>
          </select>
        </div>
      </div>
    </div>

    <!-- Nothing selected yet -->
    <div v-if="!selectedHostId || !selectedNode" class="card empty-placeholder">
      <p class="text-muted">Select a Proxmox host and node above to view Ceph cluster information.</p>
    </div>

    <template v-else>
      <!-- Tabs -->
      <div class="tab-bar">
        <button v-for="tab in tabs" :key="tab.id"
          :class="['tab-btn', activeTab === tab.id ? 'active' : '']"
          @click="switchTab(tab.id)">
          {{ tab.label }}
        </button>
      </div>

      <!-- ── SETUP (install / initialise / first monitor) ── -->
      <div v-if="setupState && setupState.state !== 'ok'" class="card setup-card">
        <div class="card-header"><h2>Set up Ceph on {{ selectedNode }}</h2></div>

        <template v-if="setupState.state === 'not_installed'">
          <p><strong>Step 1 of 3 — install the Ceph packages.</strong> The Ceph packages are not installed on this node.</p>
          <p class="text-muted text-small">
            Proxmox only offers this as the <code>pveceph install</code> command (its own web UI runs it in a terminal):
            it is not part of the REST API. Depl0y does not run it for you over SSH because it changes the node's
            APT repositories and installs packages as root, asks for confirmation, takes several minutes with no task
            to track or cancel, and has to be repeated on every node that will run Ceph. Run it yourself in the node shell:
          </p>
          <div class="selector-row">
            <div class="selector-item">
              <label class="form-label">Ceph release</label>
              <select v-model="installVersion" class="form-control">
                <option v-for="v in cephReleases" :key="v" :value="v">{{ v }}</option>
              </select>
            </div>
            <div class="selector-item">
              <label class="form-label">Repository</label>
              <select v-model="installRepository" class="form-control">
                <option v-for="r in cephRepositories" :key="r" :value="r">{{ r }}</option>
              </select>
            </div>
          </div>
          <div class="command-box mt-3">
            <code>{{ installCmd }}</code>
            <button class="btn btn-xs btn-secondary" @click="copyInstallCommand">Copy</button>
          </div>
          <div class="mt-3 action-btns">
            <router-link class="btn btn-sm btn-primary" :to="`/proxmox/${selectedHostId}/nodes/${selectedNode}/terminal`">Open node shell</router-link>
            <button class="btn btn-sm btn-secondary" @click="fetchSetupState">Check again</button>
          </div>
        </template>

        <template v-else-if="setupState.state === 'not_initialised'">
          <p><strong>Step 2 of 3 — initialise the cluster configuration.</strong> Ceph is installed but has no configuration yet. This is done once per Proxmox cluster.</p>
          <div class="selector-row">
            <div class="selector-item">
              <label class="form-label">Public network (CIDR) <span class="required">*</span></label>
              <input v-model="initForm.network" class="form-control" placeholder="e.g. 10.10.10.0/24" />
            </div>
            <div class="selector-item">
              <label class="form-label">Cluster network (CIDR, optional)</label>
              <input v-model="initForm.cluster_network" class="form-control" placeholder="separate OSD replication network" />
            </div>
          </div>
          <div class="selector-row mt-3">
            <div class="selector-item">
              <label class="form-label">Replicas (size)</label>
              <input v-model.number="initForm.size" type="number" min="1" max="7" class="form-control" />
            </div>
            <div class="selector-item">
              <label class="form-label">Minimum replicas (min_size)</label>
              <input v-model.number="initForm.min_size" type="number" min="1" max="7" class="form-control" />
            </div>
          </div>
          <p v-if="initProblem" class="text-danger text-small mt-3">{{ initProblem }}</p>
          <div class="mt-3">
            <button class="btn btn-primary btn-sm" :disabled="!!initProblem || busy" @click="initCeph">
              {{ busy ? 'Initialising…' : 'Initialise Ceph' }}
            </button>
          </div>
        </template>

        <template v-else-if="setupState.state === 'no_monitor'">
          <p><strong>Step 3 of 3 — create the first monitor.</strong> Ceph is configured but no monitor answers yet. The first monitor also creates a manager.</p>
          <button class="btn btn-primary btn-sm" :disabled="busy" @click="openCreateDaemon('mon')">Create monitor on {{ selectedNode }}</button>
        </template>

        <template v-else-if="setupState.state === 'no_quorum'">
          <p class="text-danger">Ceph monitors are configured but none answers (no quorum). Check the monitor services on the nodes before changing anything: {{ setupState.message }}</p>
        </template>

        <template v-else>
          <p class="text-danger">Could not determine the Ceph state of {{ selectedNode }}: {{ setupState.message }}</p>
        </template>
      </div>

      <!-- ── OVERVIEW TAB ── -->
      <div v-if="activeTab === 'overview'">
        <div v-if="loadingStatus" class="card loading-state">Loading Ceph status…</div>
        <div v-else-if="statusError" class="card error-state">
          <p class="text-danger">{{ statusError }}</p>
        </div>
        <template v-else-if="cephStatus">
          <!-- Health banner -->
          <div class="card health-banner" :class="healthClass">
            <div class="health-main">
              <span class="health-icon">{{ healthIcon }}</span>
              <div>
                <div class="health-label">Cluster Health</div>
                <div class="health-status">{{ healthStatus }}</div>
              </div>
            </div>
            <div v-if="healthSummary" class="health-summary">{{ healthSummary }}</div>
          </div>

          <!-- Stats grid -->
          <div class="stats-grid">
            <div class="stat-card">
              <div class="stat-label">Total OSDs</div>
              <div class="stat-value">{{ osdStats.total }}</div>
            </div>
            <div class="stat-card">
              <div class="stat-label">OSDs Up</div>
              <div class="stat-value text-success">{{ osdStats.up }}</div>
            </div>
            <div class="stat-card">
              <div class="stat-label">OSDs In</div>
              <div class="stat-value text-success">{{ osdStats.in }}</div>
            </div>
            <div class="stat-card">
              <div class="stat-label">Monitors</div>
              <div class="stat-value">{{ monCount }}</div>
            </div>
            <div class="stat-card">
              <div class="stat-label">PG Count</div>
              <div class="stat-value">{{ pgCount }}</div>
            </div>
            <div class="stat-card">
              <div class="stat-label">Total Space</div>
              <div class="stat-value">{{ formatBytes(bytesTotal) }}</div>
            </div>
            <div class="stat-card">
              <div class="stat-label">Used</div>
              <div class="stat-value text-warning">{{ formatBytes(bytesUsed) }}</div>
            </div>
            <div class="stat-card">
              <div class="stat-label">Available</div>
              <div class="stat-value text-success">{{ formatBytes(bytesAvail) }}</div>
            </div>
          </div>

          <!-- Space bar -->
          <div v-if="bytesTotal > 0" class="card">
            <div class="card-header"><h2>Space Usage</h2></div>
            <div class="usage-bar-wrap">
              <div class="usage-bar">
                <div class="usage-fill" :style="{ width: usedPercent + '%' }" :class="usedPercent > 85 ? 'usage-fill-danger' : usedPercent > 70 ? 'usage-fill-warn' : 'usage-fill-ok'"></div>
              </div>
              <span class="usage-pct">{{ usedPercent }}%</span>
            </div>
          </div>

          <!-- Health detail messages -->
          <div v-if="healthChecks.length" class="card">
            <div class="card-header"><h2>Health Details</h2></div>
            <div v-for="(check, idx) in healthChecks" :key="idx" class="health-detail-row" :class="'health-detail-' + check.severity.toLowerCase()">
              <span class="hd-severity">{{ check.severity }}</span>
              <div class="hd-body">
                <div class="hd-summary">{{ check.summary }}</div>
                <div v-if="check.detail" class="hd-detail">{{ check.detail }}</div>
              </div>
            </div>
          </div>
        </template>
      </div>

      <!-- ── OSDs TAB ── -->
      <div v-if="activeTab === 'osds'">
        <div v-if="loadingOsds" class="card loading-state">Loading OSD tree…</div>
        <div v-else-if="osdsError" class="card error-state">
          <p class="text-danger">{{ osdsError }}</p>
        </div>
        <template v-else>
          <!-- OSD Distribution visualization -->
          <div class="card">
            <div class="card-header"><h2>OSD Distribution</h2></div>
            <div v-if="osdHosts.length === 0" class="empty-state">No OSD data available.</div>
            <div v-else class="osd-tree">
              <div v-for="host in osdHosts" :key="host.name" class="osd-host-block">
                <div class="osd-host-label">
                  <span class="icon">🖥️</span> {{ host.name }}
                  <span class="badge badge-secondary ml-1">{{ host.osds.length }} OSD{{ host.osds.length !== 1 ? 's' : '' }}</span>
                </div>
                <div class="osd-chips">
                  <div v-for="osd in host.osds" :key="osd.osd"
                    class="osd-chip"
                    :class="osd.up && osd.in ? 'osd-chip-ok' : !osd.up ? 'osd-chip-down' : 'osd-chip-out'"
                    :title="`OSD.${osd.osd} — up:${osd.up} in:${osd.in}`">
                    osd.{{ osd.osd }}
                  </div>
                </div>
              </div>
            </div>
          </div>

          <!-- OSD Table -->
          <div class="card">
            <div class="card-header">
              <h2>OSD List</h2>
              <div class="action-btns">
                <span class="badge badge-secondary">{{ flatOsds.length }} total</span>
                <button @click="openCreateOsd" class="btn btn-primary btn-sm">+ Create OSD on {{ selectedNode }}</button>
              </div>
            </div>
            <div v-if="flatOsds.length === 0" class="empty-state">No OSDs found.</div>
            <div v-else class="table-wrap">
              <table class="data-table">
                <thead>
                  <tr>
                    <th>ID</th>
                    <th>Host</th>
                    <th>Device</th>
                    <th>Status</th>
                    <th>In/Out</th>
                    <th>Weight</th>
                    <th>Reweight</th>
                    <th>PGs</th>
                    <th>Read Ops</th>
                    <th>Write Ops</th>
                    <th>Actions</th>
                  </tr>
                </thead>
                <tbody>
                  <tr v-for="osd in flatOsds" :key="osd.osd">
                    <td><strong>osd.{{ osd.osd }}</strong></td>
                    <td>{{ osd.host || '—' }}</td>
                    <td class="text-mono text-small">{{ osd.device_class || '—' }}</td>
                    <td>
                      <span :class="['badge', osd.up ? 'badge-success' : 'badge-danger']">
                        {{ osd.up ? 'UP' : 'DOWN' }}
                      </span>
                    </td>
                    <td>
                      <span :class="['badge', osd.in ? 'badge-success' : 'badge-secondary']">
                        {{ osd.in ? 'IN' : 'OUT' }}
                      </span>
                    </td>
                    <td>{{ typeof osd.crush_weight === 'number' ? osd.crush_weight.toFixed(4) : '—' }}</td>
                    <td>{{ typeof osd.reweight === 'number' ? osd.reweight.toFixed(4) : '—' }}</td>
                    <td>{{ osd.pgs !== undefined ? osd.pgs : '—' }}</td>
                    <td>{{ osd.kb_read !== undefined ? formatOps(osd.kb_read) : '—' }}</td>
                    <td>{{ osd.kb_write !== undefined ? formatOps(osd.kb_write) : '—' }}</td>
                    <td>
                      <div class="action-btns">
                        <button @click="osdAction(osd, 'in')" class="btn btn-xs btn-secondary" title="Mark In" :disabled="osd.in">In</button>
                        <button @click="osdAction(osd, 'out')" class="btn btn-xs btn-secondary" title="Mark Out (Ceph moves its data to other OSDs)" :disabled="!osd.in">Out</button>
                        <button @click="osdAction(osd, 'start')" class="btn btn-xs btn-secondary" title="Start the OSD daemon" :disabled="osd.up">Start</button>
                        <button @click="osdAction(osd, 'stop')" class="btn btn-xs btn-secondary" title="Stop the OSD daemon" :disabled="!osd.up">Stop</button>
                        <button @click="openDestroyOsd(osd)" class="btn btn-xs btn-danger"
                          :title="osdDestroyProblem(osd, selectedNode) || 'Destroy this OSD'">Destroy</button>
                      </div>
                    </td>
                  </tr>
                </tbody>
              </table>
            </div>
          </div>
        </template>
      </div>

      <!-- ── POOLS TAB ── -->
      <div v-if="activeTab === 'pools'">
        <div class="card">
          <div class="card-header">
            <h2>Ceph Pools</h2>
            <button @click="openCreatePool" class="btn btn-primary btn-sm">+ Create Pool</button>
          </div>
          <div v-if="loadingPools" class="loading-state">Loading pools…</div>
          <div v-else-if="poolsError" class="text-danger p-3">{{ poolsError }}</div>
          <div v-else-if="cephPools.length === 0" class="empty-state">No Ceph pools found.</div>
          <div v-else class="table-wrap">
            <table class="data-table">
              <thead>
                <tr>
                  <th>Name</th>
                  <th>ID</th>
                  <th>Type</th>
                  <th>Size</th>
                  <th>Min-Size</th>
                  <th>PG Num</th>
                  <th>PGP Num</th>
                  <th>Used</th>
                  <th>% Used</th>
                  <th>Actions</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="pool in cephPools" :key="pool.pool_name || pool.pool">
                  <td><strong>{{ pool.pool_name || pool.pool }}</strong></td>
                  <td>{{ pool.pool }}</td>
                  <td>
                    <span class="badge badge-secondary">{{ pool.type || 'replicated' }}</span>
                  </td>
                  <td>{{ pool.size || '—' }}</td>
                  <td>{{ pool.min_size || '—' }}</td>
                  <td>{{ pool.pg_num || '—' }}</td>
                  <td>{{ pool.pg_placement_num || pool.pgp_num || '—' }}</td>
                  <td>{{ pool.bytes_used !== undefined ? formatBytes(pool.bytes_used) : '—' }}</td>
                  <td>
                    <span v-if="pool.percent_used !== undefined" :class="['badge', pool.percent_used > 85 ? 'badge-danger' : pool.percent_used > 70 ? 'badge-warning' : 'badge-success']">
                      {{ pool.percent_used.toFixed(1) }}%
                    </span>
                    <span v-else>—</span>
                  </td>
                  <td>
                    <button @click="confirmDeletePool(pool)" class="btn btn-xs btn-danger">Delete</button>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
        </div>
      </div>

      <!-- ── MONITORS TAB ── -->
      <div v-if="activeTab === 'monitors'">
        <div v-if="loadingMons" class="card loading-state">Loading monitors…</div>
        <div v-else-if="monsError" class="card error-state">
          <p class="text-danger">{{ monsError }}</p>
        </div>
        <template v-else>
          <!-- Quorum visualization -->
          <div class="card">
            <div class="card-header"><h2>Monitor Quorum</h2></div>
            <div class="quorum-row">
              <div v-for="mon in cephMons" :key="mon.name" class="quorum-node" :class="mon.quorum ? 'quorum-ok' : 'quorum-warn'">
                <div class="quorum-icon">{{ mon.quorum ? '✓' : '✗' }}</div>
                <div class="quorum-name">{{ mon.name }}</div>
                <div class="quorum-rank">Rank {{ mon.rank !== undefined ? mon.rank : '?' }}</div>
              </div>
            </div>
            <div v-if="cephMons.length === 0" class="empty-state">No monitor data available.</div>
          </div>

          <!-- Monitors table -->
          <div class="card">
            <div class="card-header">
              <h2>Monitors</h2>
              <div class="action-btns">
                <span class="badge badge-secondary">{{ cephMons.length }} total</span>
                <button @click="openCreateDaemon('mon')" class="btn btn-primary btn-sm">+ Create Monitor on {{ selectedNode }}</button>
              </div>
            </div>
            <div v-if="cephMons.length === 0" class="empty-state">No monitors found.</div>
            <div v-else class="table-wrap">
              <table class="data-table">
                <thead>
                  <tr>
                    <th>Name</th>
                    <th>Address</th>
                    <th>Rank</th>
                    <th>In Quorum</th>
                    <th>State</th>
                    <th>Actions</th>
                  </tr>
                </thead>
                <tbody>
                  <tr v-for="mon in cephMons" :key="mon.name">
                    <td><strong>{{ mon.name }}</strong></td>
                    <td class="text-mono text-small">{{ mon.addr || mon.public_addr || '—' }}</td>
                    <td>{{ mon.rank !== undefined ? mon.rank : '—' }}</td>
                    <td>
                      <span :class="['badge', mon.quorum ? 'badge-success' : 'badge-danger']">
                        {{ mon.quorum ? 'Yes' : 'No' }}
                      </span>
                    </td>
                    <td>{{ mon.state || '—' }}</td>
                    <td>
                      <button @click="openDestroyDaemon('mon', mon)" class="btn btn-xs btn-danger"
                        :title="monRemovalProblem(cephMons, mon.name, selectedNode) || 'Remove this monitor'">Destroy</button>
                    </td>
                  </tr>
                </tbody>
              </table>
            </div>
          </div>

          <!-- Managers -->
          <div class="card">
            <div class="card-header">
              <h2>Managers</h2>
              <div class="action-btns">
                <span class="badge badge-secondary">{{ cephMgrs.length }} total</span>
                <button @click="openCreateDaemon('mgr')" class="btn btn-primary btn-sm">+ Create Manager on {{ selectedNode }}</button>
              </div>
            </div>
            <div v-if="mgrsError" class="text-danger p-3">{{ mgrsError }}</div>
            <div v-else-if="cephMgrs.length === 0" class="empty-state">No managers found.</div>
            <div v-else class="table-wrap">
              <table class="data-table">
                <thead>
                  <tr><th>Name</th><th>Host</th><th>Address</th><th>State</th><th>Actions</th></tr>
                </thead>
                <tbody>
                  <tr v-for="mgr in cephMgrs" :key="mgr.name">
                    <td><strong>{{ mgr.name }}</strong></td>
                    <td>{{ mgr.host || '—' }}</td>
                    <td class="text-mono text-small">{{ mgr.addr || '—' }}</td>
                    <td><span :class="['badge', mgr.state === 'active' ? 'badge-success' : 'badge-secondary']">{{ mgr.state || '—' }}</span></td>
                    <td>
                      <button @click="openDestroyDaemon('mgr', mgr)" class="btn btn-xs btn-danger"
                        :title="mgrRemovalProblem(cephMgrs, mgr.name, selectedNode) || 'Remove this manager'">Destroy</button>
                    </td>
                  </tr>
                </tbody>
              </table>
            </div>
          </div>
        </template>
      </div>

      <!-- ── CEPHFS TAB ── -->
      <div v-if="activeTab === 'cephfs'">
        <div class="card">
          <div class="card-header">
            <h2>Metadata Servers (MDS)</h2>
            <button @click="openCreateDaemon('mds')" class="btn btn-primary btn-sm">+ Create MDS on {{ selectedNode }}</button>
          </div>
          <div v-if="loadingFs" class="loading-state">Loading…</div>
          <div v-else-if="fsError" class="text-danger p-3">{{ fsError }}</div>
          <div v-else-if="cephMds.length === 0" class="empty-state">No metadata servers. CephFS needs at least one.</div>
          <div v-else class="table-wrap">
            <table class="data-table">
              <thead>
                <tr><th>Name</th><th>Host</th><th>Address</th><th>State</th><th>Actions</th></tr>
              </thead>
              <tbody>
                <tr v-for="mds in cephMds" :key="mds.name">
                  <td><strong>{{ mds.name }}</strong></td>
                  <td>{{ mds.host || '—' }}</td>
                  <td class="text-mono text-small">{{ mds.addr || '—' }}</td>
                  <td><span :class="['badge', String(mds.state || '').includes('active') ? 'badge-success' : 'badge-secondary']">{{ mds.state || '—' }}</span></td>
                  <td>
                    <button @click="openDestroyDaemon('mds', mds)" class="btn btn-xs btn-danger"
                      :title="mdsRemovalProblem(cephMds, cephFs, mds.name, selectedNode) || 'Remove this MDS'">Destroy</button>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
        </div>

        <div class="card">
          <div class="card-header">
            <h2>CephFS</h2>
            <button @click="openCreateFs" class="btn btn-primary btn-sm" :disabled="cephMds.length === 0"
              :title="cephMds.length === 0 ? 'Create a metadata server first' : ''">+ Create CephFS</button>
          </div>
          <div v-if="!loadingFs && cephFs.length === 0" class="empty-state">No CephFS filesystems.</div>
          <div v-else-if="cephFs.length" class="table-wrap">
            <table class="data-table">
              <thead>
                <tr><th>Name</th><th>Data pool</th><th>Metadata pool</th><th>Actions</th></tr>
              </thead>
              <tbody>
                <tr v-for="fs in cephFs" :key="fs.name">
                  <td><strong>{{ fs.name }}</strong></td>
                  <td class="text-mono text-small">{{ fs.data_pool || '—' }}</td>
                  <td class="text-mono text-small">{{ fs.metadata_pool || '—' }}</td>
                  <td><button @click="openDestroyFs(fs)" class="btn btn-xs btn-danger">Destroy</button></td>
                </tr>
              </tbody>
            </table>
          </div>
        </div>
      </div>

      <!-- ── CONFIG TAB ── -->
      <div v-if="activeTab === 'config'">
        <div class="card">
          <div class="card-header">
            <h2>Ceph Configuration</h2>
            <p class="card-subtitle">Key cluster configuration parameters from ceph status</p>
          </div>
          <div v-if="loadingStatus" class="loading-state">Loading config…</div>
          <div v-else-if="!cephStatus" class="empty-state">No configuration data available.</div>
          <div v-else class="config-grid">
            <div v-for="item in configItems" :key="item.key" class="config-row">
              <div class="config-key">{{ item.label }}</div>
              <div class="config-value">
                <template v-if="editingKey === item.key">
                  <input v-model="editValue" class="form-control form-control-sm config-input" @keyup.enter="saveConfig(item)" @keyup.escape="editingKey = null" />
                  <button @click="saveConfig(item)" class="btn btn-xs btn-primary ml-1">Save</button>
                  <button @click="editingKey = null" class="btn btn-xs btn-secondary ml-1">Cancel</button>
                </template>
                <template v-else>
                  <span class="config-val-text">{{ item.value }}</span>
                  <button v-if="item.editable" @click="startEdit(item)" class="btn btn-xs btn-secondary ml-2">Edit</button>
                </template>
              </div>
            </div>
          </div>
        </div>
      </div>
    </template>

    <!-- ── CREATE POOL MODAL ── -->
    <div v-if="showCreatePool" class="modal-overlay" @click.self="showCreatePool = false">
      <div class="modal-box">
        <div class="modal-header">
          <h3>Create Ceph Pool</h3>
          <button class="modal-close" @click="showCreatePool = false">&times;</button>
        </div>
        <div class="modal-body">
          <div class="form-group">
            <label class="form-label">Pool Name <span class="required">*</span></label>
            <input v-model="newPool.name" class="form-control" placeholder="e.g. rbd, cephfs-data" />
          </div>
          <div class="form-group">
            <label class="form-label">Type</label>
            <select v-model="newPool.type" class="form-control">
              <option value="replicated">Replicated</option>
              <option value="erasure">Erasure</option>
            </select>
          </div>
          <div class="form-group">
            <label class="form-label">Size (Replicas)</label>
            <input v-model.number="newPool.size" class="form-control" type="number" min="1" max="10" />
          </div>
          <div class="form-group">
            <label class="form-label">PG Num</label>
            <input v-model.number="newPool.pg_num" class="form-control" type="number" min="1" />
          </div>
        </div>
        <div class="modal-footer">
          <button @click="showCreatePool = false" class="btn btn-secondary">Cancel</button>
          <button @click="createPool" class="btn btn-primary" :disabled="!newPool.name || creatingPool">
            {{ creatingPool ? 'Creating…' : 'Create Pool' }}
          </button>
        </div>
      </div>
    </div>

    <!-- ── DELETE POOL CONFIRM ── -->
    <div v-if="showDeletePool" class="modal-overlay" @click.self="showDeletePool = false">
      <div class="modal-box modal-box-sm">
        <div class="modal-header">
          <h3>Delete Pool</h3>
          <button class="modal-close" @click="showDeletePool = false">&times;</button>
        </div>
        <div class="modal-body">
          <p>Are you absolutely sure you want to delete pool <strong>{{ poolToDelete?.pool_name || poolToDelete?.pool }}</strong>?</p>
          <p class="text-danger text-small">This operation is <strong>irreversible</strong> and will permanently destroy all data in this pool.</p>
          <div class="form-group mt-3">
            <label class="form-label">Type the pool name to confirm:</label>
            <input v-model="deleteConfirmName" class="form-control" :placeholder="poolToDelete?.pool_name || poolToDelete?.pool" />
          </div>
          <label class="check-label"><input type="checkbox" v-model="deletePoolRemoveStorages" /> Also remove Proxmox storage entries that use this pool</label>
        </div>
        <div class="modal-footer">
          <button @click="showDeletePool = false" class="btn btn-secondary">Cancel</button>
          <button @click="deletePool"
            :disabled="deleteConfirmName !== (poolToDelete?.pool_name || poolToDelete?.pool) || deletingPool"
            class="btn btn-danger">
            {{ deletingPool ? 'Deleting…' : 'Delete Pool' }}
          </button>
        </div>
      </div>
    </div>

    <!-- ── OSD ACTION CONFIRM ── -->
    <div v-if="showOsdAction" class="modal-overlay" @click.self="showOsdAction = false">
      <div class="modal-box modal-box-sm">
        <div class="modal-header">
          <h3>OSD Action</h3>
          <button class="modal-close" @click="showOsdAction = false">&times;</button>
        </div>
        <div class="modal-body">
          <p v-if="pendingAction === 'start' || pendingAction === 'stop'">{{ pendingAction === 'start' ? 'Start' : 'Stop' }} the daemon of <strong>osd.{{ pendingOsd?.osd }}</strong>?</p>
          <p v-else>Mark <strong>osd.{{ pendingOsd?.osd }}</strong> as <strong>{{ pendingAction }}</strong>?</p>
          <p v-if="pendingAction === 'out'" class="text-muted text-small">Ceph starts moving this OSD's data to the other OSDs. Wait until all placement groups are active+clean before stopping or destroying it.</p>
          <p v-else-if="pendingAction === 'stop'" class="text-muted text-small">Ceph refuses if stopping it now would leave placement groups without enough copies.</p>
          <p v-else class="text-muted text-small">This changes the OSD state in the cluster. Proceed with caution.</p>
        </div>
        <div class="modal-footer">
          <button @click="showOsdAction = false" class="btn btn-secondary">Cancel</button>
          <button @click="executeOsdAction" class="btn btn-primary" :disabled="executingOsdAction">
            {{ executingOsdAction ? 'Applying…' : 'Confirm' }}
          </button>
        </div>
      </div>
    </div>

    <!-- ── CREATE OSD MODAL ── -->
    <div v-if="showCreateOsd" class="modal-overlay" @click.self="showCreateOsd = false">
      <div class="modal-box modal-box-lg">
        <div class="modal-header">
          <h3>Create OSD on {{ selectedNode }}</h3>
          <button class="modal-close" @click="showCreateOsd = false">&times;</button>
        </div>
        <div class="modal-body">
          <div v-if="loadingDisks" class="loading-state">Loading disks…</div>
          <div v-else-if="disksError" class="text-danger">{{ disksError }}</div>
          <template v-else>
            <p class="text-muted text-small">Only unused disks can become an OSD. The OS disk and disks already holding data, LVM, ZFS or another OSD are greyed out with the reason.</p>
            <div class="table-wrap">
              <table class="data-table">
                <thead><tr><th></th><th>Device</th><th>Type</th><th>Size</th><th>Model</th><th>Status</th></tr></thead>
                <tbody>
                  <tr v-for="d in cephDisks" :key="d.devpath" :class="{ 'row-disabled': !d.eligible }">
                    <td><input type="radio" name="osd-dev" :value="d.devpath" v-model="newOsd.dev" :disabled="!d.eligible" /></td>
                    <td class="text-mono">{{ d.devpath }}</td>
                    <td>{{ d.type || '—' }}</td>
                    <td>{{ formatBytes(d.size) }}</td>
                    <td class="text-small">{{ d.model || '—' }}</td>
                    <td>
                      <span v-if="d.eligible" class="badge badge-success">eligible</span>
                      <span v-else class="text-small text-muted">{{ d.reason }}</span>
                    </td>
                  </tr>
                </tbody>
              </table>
            </div>
            <p v-if="!eligibleDisks.length" class="text-danger text-small mt-3">No unused disk on this node.</p>
            <div class="selector-row mt-3">
              <div class="selector-item">
                <label class="form-label">DB disk (optional)</label>
                <select v-model="newOsd.db_dev" class="form-control">
                  <option value="">Same as OSD disk</option>
                  <option v-for="d in auxDisks" :key="d.devpath" :value="d.devpath" :disabled="d.devpath === newOsd.dev">{{ d.devpath }} ({{ d.type }}, {{ formatBytes(d.size) }})</option>
                </select>
              </div>
              <div class="selector-item">
                <label class="form-label">WAL disk (optional)</label>
                <select v-model="newOsd.wal_dev" class="form-control">
                  <option value="">Same as DB / OSD disk</option>
                  <option v-for="d in auxDisks" :key="d.devpath" :value="d.devpath" :disabled="d.devpath === newOsd.dev">{{ d.devpath }} ({{ d.type }}, {{ formatBytes(d.size) }})</option>
                </select>
              </div>
            </div>
            <div class="selector-row mt-3">
              <div class="selector-item">
                <label class="form-label">Device class (optional)</label>
                <input v-model="newOsd.crush_device_class" class="form-control" placeholder="auto (hdd / ssd / nvme)" />
              </div>
              <div class="selector-item">
                <label class="check-label mt-3"><input type="checkbox" v-model="newOsd.encrypted" /> Encrypt the OSD</label>
              </div>
            </div>
          </template>
        </div>
        <div class="modal-footer">
          <button @click="showCreateOsd = false" class="btn btn-secondary">Cancel</button>
          <button @click="createOsd" class="btn btn-primary" :disabled="!newOsd.dev || busy">
            {{ busy ? 'Creating…' : 'Create OSD' }}
          </button>
        </div>
      </div>
    </div>

    <!-- ── DESTROY OSD MODAL ── -->
    <div v-if="showDestroyOsd" class="modal-overlay" @click.self="showDestroyOsd = false">
      <div class="modal-box modal-box-sm">
        <div class="modal-header">
          <h3>Destroy osd.{{ osdToDestroy?.osd }}</h3>
          <button class="modal-close" @click="showDestroyOsd = false">&times;</button>
        </div>
        <div class="modal-body">
          <template v-if="destroyOsdProblem">
            <p class="text-danger"><strong>Not allowed yet.</strong></p>
            <p>{{ destroyOsdProblem }}</p>
          </template>
          <template v-else>
            <p>This removes <strong>osd.{{ osdToDestroy?.osd }}</strong> from the cluster. It is irreversible.</p>
            <label class="check-label"><input type="checkbox" v-model="destroyOsdCleanup" /> Also wipe the disk (partition table and LVM) so it can be reused</label>
            <div class="form-group mt-3">
              <label class="form-label">Type <code>osd.{{ osdToDestroy?.osd }}</code> to confirm:</label>
              <input v-model="destroyOsdConfirm" class="form-control" :placeholder="`osd.${osdToDestroy?.osd}`" />
            </div>
          </template>
        </div>
        <div class="modal-footer">
          <button @click="showDestroyOsd = false" class="btn btn-secondary">{{ destroyOsdProblem ? 'Close' : 'Cancel' }}</button>
          <button v-if="!destroyOsdProblem" @click="destroyOsd" class="btn btn-danger"
            :disabled="destroyOsdConfirm !== `osd.${osdToDestroy?.osd}` || busy">
            {{ busy ? 'Destroying…' : 'Destroy OSD' }}
          </button>
        </div>
      </div>
    </div>

    <!-- ── CREATE MON / MGR / MDS MODAL ── -->
    <div v-if="daemonCreate" class="modal-overlay" @click.self="daemonCreate = null">
      <div class="modal-box modal-box-sm">
        <div class="modal-header">
          <h3>Create {{ daemonLabels[daemonCreate.kind] }} on {{ selectedNode }}</h3>
          <button class="modal-close" @click="daemonCreate = null">&times;</button>
        </div>
        <div class="modal-body">
          <div class="form-group">
            <label class="form-label">Name</label>
            <input v-model="daemonCreate.name" class="form-control" />
          </div>
          <div v-if="daemonCreate.kind === 'mon'" class="form-group">
            <label class="form-label">Monitor address (optional)</label>
            <input v-model="daemonCreate.mon_address" class="form-control" placeholder="auto: this node's IP in the public network" />
          </div>
          <label v-if="daemonCreate.kind === 'mds'" class="check-label"><input type="checkbox" v-model="daemonCreate.hotstandby" /> Hot standby (follows the active MDS journal)</label>
          <p v-if="daemonCreate.name && !nameOk(daemonCreate.name)" class="text-danger text-small">Use letters, digits and '-' only.</p>
        </div>
        <div class="modal-footer">
          <button @click="daemonCreate = null" class="btn btn-secondary">Cancel</button>
          <button @click="createDaemon" class="btn btn-primary" :disabled="!nameOk(daemonCreate.name) || busy">
            {{ busy ? 'Creating…' : 'Create' }}
          </button>
        </div>
      </div>
    </div>

    <!-- ── REMOVE MON / MGR / MDS MODAL ── -->
    <div v-if="daemonDestroy" class="modal-overlay" @click.self="daemonDestroy = null">
      <div class="modal-box modal-box-sm">
        <div class="modal-header">
          <h3>Remove {{ daemonLabels[daemonDestroy.kind] }} {{ daemonDestroy.name }}</h3>
          <button class="modal-close" @click="daemonDestroy = null">&times;</button>
        </div>
        <div class="modal-body">
          <template v-if="daemonDestroy.problem">
            <p class="text-danger"><strong>Not allowed.</strong></p>
            <p>{{ daemonDestroy.problem }}</p>
          </template>
          <p v-else>Remove {{ daemonLabels[daemonDestroy.kind] }} <strong>{{ daemonDestroy.name }}</strong> from {{ selectedNode }}?</p>
        </div>
        <div class="modal-footer">
          <button @click="daemonDestroy = null" class="btn btn-secondary">{{ daemonDestroy.problem ? 'Close' : 'Cancel' }}</button>
          <button v-if="!daemonDestroy.problem" @click="destroyDaemon" class="btn btn-danger" :disabled="busy">
            {{ busy ? 'Removing…' : 'Remove' }}
          </button>
        </div>
      </div>
    </div>

    <!-- ── CREATE CEPHFS MODAL ── -->
    <div v-if="showCreateFs" class="modal-overlay" @click.self="showCreateFs = false">
      <div class="modal-box modal-box-sm">
        <div class="modal-header">
          <h3>Create CephFS</h3>
          <button class="modal-close" @click="showCreateFs = false">&times;</button>
        </div>
        <div class="modal-body">
          <div class="form-group">
            <label class="form-label">Name</label>
            <input v-model="newFs.name" class="form-control" />
          </div>
          <div class="form-group">
            <label class="form-label">PG num (data pool)</label>
            <input v-model.number="newFs.pg_num" type="number" min="8" class="form-control" />
          </div>
          <label class="check-label"><input type="checkbox" v-model="newFs.add_storage" /> Add as Proxmox storage</label>
        </div>
        <div class="modal-footer">
          <button @click="showCreateFs = false" class="btn btn-secondary">Cancel</button>
          <button @click="createFs" class="btn btn-primary" :disabled="!nameOk(newFs.name) || busy">
            {{ busy ? 'Creating…' : 'Create CephFS' }}
          </button>
        </div>
      </div>
    </div>

    <!-- ── DESTROY CEPHFS MODAL ── -->
    <div v-if="showDestroyFs" class="modal-overlay" @click.self="showDestroyFs = false">
      <div class="modal-box modal-box-sm">
        <div class="modal-header">
          <h3>Destroy CephFS {{ fsToDestroy?.name }}</h3>
          <button class="modal-close" @click="showDestroyFs = false">&times;</button>
        </div>
        <div class="modal-body">
          <p class="text-danger text-small">Irreversible. Unmount it everywhere and disable any Proxmox storage using it first; Proxmox refuses while it is still in use.</p>
          <label class="check-label"><input type="checkbox" v-model="destroyFsRemovePools" /> Also delete its data and metadata pools (all files are lost)</label>
          <label class="check-label"><input type="checkbox" v-model="destroyFsRemoveStorages" /> Also remove its Proxmox storage entries</label>
          <div class="form-group mt-3">
            <label class="form-label">Type the filesystem name to confirm:</label>
            <input v-model="destroyFsConfirm" class="form-control" :placeholder="fsToDestroy?.name" />
          </div>
        </div>
        <div class="modal-footer">
          <button @click="showDestroyFs = false" class="btn btn-secondary">Cancel</button>
          <button @click="destroyFs" class="btn btn-danger" :disabled="destroyFsConfirm !== fsToDestroy?.name || busy">
            {{ busy ? 'Destroying…' : 'Destroy CephFS' }}
          </button>
        </div>
      </div>
    </div>
  </div>
</template>

<script>
import { ref, computed, onMounted, watch } from 'vue'
import api from '@/services/api'
import { useToast } from 'vue-toastification'
import {
  CEPH_RELEASES, CEPH_REPOSITORIES, NAME_RE, installCommand, flattenOsdTree, osdDestroyProblem,
  monRemovalProblem, mgrRemovalProblem, mdsRemovalProblem, validCidr,
} from '@/utils/ceph'
import { copyToClipboard } from '@/utils/clipboard'

export default {
  name: 'CephManager',
  setup() {
    const toast = useToast()

    // ── Selectors ─────────────────────────────────────────────────────────────
    const hosts = ref([])
    const nodes = ref([])
    const selectedHostId = ref('')
    const selectedNode = ref('')
    const loadingHosts = ref(false)
    const loadingNodes = ref(false)

    // ── Tab state ─────────────────────────────────────────────────────────────
    const activeTab = ref('overview')
    const tabs = [
      { id: 'overview', label: 'Overview' },
      { id: 'osds', label: 'OSDs' },
      { id: 'pools', label: 'Pools' },
      { id: 'monitors', label: 'Monitors & Managers' },
      { id: 'cephfs', label: 'CephFS' },
      { id: 'config', label: 'Config' },
    ]

    // ── Status / overview ─────────────────────────────────────────────────────
    const cephStatus = ref(null)
    const loadingStatus = ref(false)
    const statusError = ref('')

    // ── OSDs ──────────────────────────────────────────────────────────────────
    const cephOsds = ref(null)
    const loadingOsds = ref(false)
    const osdsError = ref('')

    // ── Pools ─────────────────────────────────────────────────────────────────
    const cephPools = ref([])
    const loadingPools = ref(false)
    const poolsError = ref('')

    // ── Monitors ──────────────────────────────────────────────────────────────
    const cephMons = ref([])
    const loadingMons = ref(false)
    const monsError = ref('')

    // ── Setup (install / init) ────────────────────────────────────────────────
    const setupState = ref(null)
    const installVersion = ref(CEPH_RELEASES[0])
    const installRepository = ref(CEPH_REPOSITORIES[0])
    const initForm = ref({ network: '', cluster_network: '', size: 3, min_size: 2 })
    const busy = ref(false)

    // ── Managers / MDS / CephFS ───────────────────────────────────────────────
    const cephMgrs = ref([])
    const mgrsError = ref('')
    const cephMds = ref([])
    const cephFs = ref([])
    const loadingFs = ref(false)
    const fsError = ref('')

    // ── OSD create / destroy ──────────────────────────────────────────────────
    const cephDisks = ref([])
    const loadingDisks = ref(false)
    const disksError = ref('')
    const showCreateOsd = ref(false)
    const newOsd = ref({ dev: '', db_dev: '', wal_dev: '', encrypted: false, crush_device_class: '' })
    const showDestroyOsd = ref(false)
    const osdToDestroy = ref(null)
    const destroyOsdConfirm = ref('')
    const destroyOsdCleanup = ref(false)

    const daemonLabels = { mon: 'monitor', mgr: 'manager', mds: 'metadata server' }
    const daemonCreate = ref(null)
    const daemonDestroy = ref(null)

    const showCreateFs = ref(false)
    const newFs = ref({ name: 'cephfs', pg_num: 128, add_storage: true })
    const showDestroyFs = ref(false)
    const fsToDestroy = ref(null)
    const destroyFsConfirm = ref('')
    const destroyFsRemovePools = ref(false)
    const destroyFsRemoveStorages = ref(false)
    const deletePoolRemoveStorages = ref(false)

    // ── Modals ────────────────────────────────────────────────────────────────
    const showCreatePool = ref(false)
    const creatingPool = ref(false)
    const newPool = ref({ name: '', type: 'replicated', size: 3, pg_num: 128 })

    const showDeletePool = ref(false)
    const deletingPool = ref(false)
    const poolToDelete = ref(null)
    const deleteConfirmName = ref('')

    const showOsdAction = ref(false)
    const executingOsdAction = ref(false)
    const pendingOsd = ref(null)
    const pendingAction = ref('')

    // ── Config editing ────────────────────────────────────────────────────────
    const editingKey = ref(null)
    const editValue = ref('')

    // ── Loading aggregate ─────────────────────────────────────────────────────
    const loading = computed(() =>
      loadingStatus.value || loadingOsds.value || loadingPools.value || loadingMons.value
    )

    // ── Health computed ───────────────────────────────────────────────────────
    const healthStatus = computed(() => {
      return cephStatus.value?.health?.status || cephStatus.value?.status || 'UNKNOWN'
    })

    const healthClass = computed(() => {
      const s = healthStatus.value
      if (s === 'HEALTH_OK') return 'health-ok'
      if (s === 'HEALTH_WARN') return 'health-warn'
      if (s === 'HEALTH_ERR') return 'health-err'
      return 'health-unknown'
    })

    const healthIcon = computed(() => {
      const s = healthStatus.value
      if (s === 'HEALTH_OK') return '✅'
      if (s === 'HEALTH_WARN') return '⚠️'
      if (s === 'HEALTH_ERR') return '❌'
      return '❓'
    })

    const healthSummary = computed(() => {
      const checks = cephStatus.value?.health?.checks
      if (!checks) return ''
      return Object.values(checks).map(c => c.summary?.message || '').filter(Boolean).join(' | ')
    })

    const healthChecks = computed(() => {
      const checks = cephStatus.value?.health?.checks
      if (!checks) return []
      return Object.entries(checks).map(([key, val]) => ({
        key,
        severity: val.severity || 'HEALTH_WARN',
        summary: val.summary?.message || key,
        detail: val.detail?.map(d => d.message).join('; ') || '',
      }))
    })

    // ── OSD stats ─────────────────────────────────────────────────────────────
    const osdStats = computed(() => {
      const osdmap = cephStatus.value?.osdmap
      if (!osdmap) return { total: 0, up: 0, in: 0 }
      return {
        total: osdmap.num_osds || 0,
        up: osdmap.num_up_osds || 0,
        in: osdmap.num_in_osds || 0,
      }
    })

    const monCount = computed(() => {
      return cephStatus.value?.monmap?.num_mons || cephMons.value.length || 0
    })

    const pgCount = computed(() => {
      return cephStatus.value?.pgmap?.num_pgs || 0
    })

    const bytesTotal = computed(() => cephStatus.value?.pgmap?.bytes_total || 0)
    const bytesUsed = computed(() => cephStatus.value?.pgmap?.bytes_used || 0)
    const bytesAvail = computed(() => cephStatus.value?.pgmap?.bytes_avail || 0)

    const usedPercent = computed(() => {
      if (!bytesTotal.value) return 0
      return Math.round((bytesUsed.value / bytesTotal.value) * 100)
    })

    // ── OSD tree ──────────────────────────────────────────────────────────────
    // Proxmox returns { root: { children: [host → osd…] } }; flattenOsdTree
    // also copes with a flat list.
    const flatOsds = computed(() => flattenOsdTree(cephOsds.value))

    const osdHosts = computed(() => {
      const byHost = {}
      for (const osd of flatOsds.value) {
        const key = osd.host || 'unknown'
        if (!byHost[key]) byHost[key] = []
        byHost[key].push(osd)
      }
      return Object.entries(byHost).map(([name, osds]) => ({ name, osds }))
    })

    const installCmd = computed(() => installCommand(installVersion.value, installRepository.value))

    const initProblem = computed(() => {
      const f = initForm.value
      if (!validCidr(f.network)) return 'Enter the public network as a CIDR, e.g. 10.10.10.0/24.'
      if (f.cluster_network && !validCidr(f.cluster_network)) return 'The cluster network must be a CIDR too.'
      if (f.size && f.min_size && f.min_size > f.size) return 'min_size cannot be larger than size.'
      return ''
    })

    const eligibleDisks = computed(() => cephDisks.value.filter(d => d.eligible))
    // DB/WAL may go on an unused disk or one already carrying Ceph volumes, never the OS disk.
    const auxDisks = computed(() => cephDisks.value.filter(d => d.eligible || (d.ceph_osds || []).length))

    const destroyOsdProblem = computed(() => {
      if (!osdToDestroy.value) return null
      const current = flatOsds.value.find(o => o.osd === osdToDestroy.value.osd) || null
      return osdDestroyProblem(current, selectedNode.value)
    })

    // ── Config items ──────────────────────────────────────────────────────────
    const configItems = computed(() => {
      if (!cephStatus.value) return []
      const s = cephStatus.value
      return [
        { key: 'fsid', label: 'FSID', value: s.fsid || '—', editable: false },
        { key: 'health_status', label: 'Health Status', value: healthStatus.value, editable: false },
        { key: 'osd_total', label: 'Total OSDs', value: osdStats.value.total, editable: false },
        { key: 'osd_up', label: 'OSDs Up', value: osdStats.value.up, editable: false },
        { key: 'osd_in', label: 'OSDs In', value: osdStats.value.in, editable: false },
        { key: 'mon_count', label: 'Monitor Count', value: monCount.value, editable: false },
        { key: 'pg_count', label: 'PG Count', value: pgCount.value, editable: false },
        { key: 'bytes_total', label: 'Total Space', value: formatBytes(bytesTotal.value), editable: false },
        { key: 'bytes_used', label: 'Used Space', value: formatBytes(bytesUsed.value), editable: false },
        { key: 'bytes_avail', label: 'Available Space', value: formatBytes(bytesAvail.value), editable: false },
        { key: 'used_pct', label: 'Used %', value: usedPercent.value + '%', editable: false },
        {
          key: 'election_epoch',
          label: 'Election Epoch',
          value: s.election_epoch || s.monmap?.epoch || '—',
          editable: false,
        },
      ]
    })

    // ── Helpers ───────────────────────────────────────────────────────────────
    function formatBytes(bytes) {
      if (!bytes || bytes === 0) return '0 B'
      const units = ['B', 'KB', 'MB', 'GB', 'TB', 'PB']
      let i = 0
      let val = bytes
      while (val >= 1024 && i < units.length - 1) {
        val /= 1024
        i++
      }
      return `${val.toFixed(i > 0 ? 1 : 0)} ${units[i]}`
    }

    function formatOps(val) {
      if (val === undefined || val === null) return '—'
      if (val >= 1000000) return (val / 1000000).toFixed(1) + 'M'
      if (val >= 1000) return (val / 1000).toFixed(1) + 'K'
      return String(val)
    }

    // ── Data fetching ─────────────────────────────────────────────────────────
    async function fetchHosts() {
      loadingHosts.value = true
      try {
        const res = await api.proxmox.listHosts()
        hosts.value = res.data || []
      } catch (e) {
        toast.error('Failed to load hosts')
      } finally {
        loadingHosts.value = false
      }
    }

    async function fetchNodes() {
      if (!selectedHostId.value) return
      loadingNodes.value = true
      nodes.value = []
      try {
        const res = await api.pveNode.clusterResources(selectedHostId.value, 'node')
        nodes.value = res.data || []
      } catch (e) {
        toast.error('Failed to load nodes')
      } finally {
        loadingNodes.value = false
      }
    }

    async function fetchStatus() {
      if (!selectedHostId.value || !selectedNode.value) return
      loadingStatus.value = true
      statusError.value = ''
      try {
        const res = await api.storage.getCephStatus(selectedHostId.value, selectedNode.value)
        cephStatus.value = res.data
      } catch (e) {
        statusError.value = e?.response?.data?.detail || 'Failed to fetch Ceph status'
        cephStatus.value = null
      } finally {
        loadingStatus.value = false
      }
    }

    async function fetchOsds() {
      if (!selectedHostId.value || !selectedNode.value) return
      loadingOsds.value = true
      osdsError.value = ''
      try {
        const res = await api.storage.getCephOsds(selectedHostId.value, selectedNode.value)
        cephOsds.value = res.data
      } catch (e) {
        osdsError.value = e?.response?.data?.detail || 'Failed to fetch OSD data'
        cephOsds.value = null
      } finally {
        loadingOsds.value = false
      }
    }

    async function fetchPools() {
      if (!selectedHostId.value || !selectedNode.value) return
      loadingPools.value = true
      poolsError.value = ''
      try {
        const res = await api.storage.getCephPools(selectedHostId.value, selectedNode.value)
        cephPools.value = res.data || []
      } catch (e) {
        poolsError.value = e?.response?.data?.detail || 'Failed to fetch pools'
        cephPools.value = []
      } finally {
        loadingPools.value = false
      }
    }

    async function fetchMons() {
      if (!selectedHostId.value || !selectedNode.value) return
      loadingMons.value = true
      monsError.value = ''
      try {
        const res = await api.storage.getCephMons(selectedHostId.value, selectedNode.value)
        cephMons.value = res.data || []
      } catch (e) {
        monsError.value = e?.response?.data?.detail || 'Failed to fetch monitors'
        cephMons.value = []
      } finally {
        loadingMons.value = false
      }
    }

    async function fetchSetupState() {
      if (!selectedHostId.value || !selectedNode.value) return
      try {
        const res = await api.storage.getCephSetupState(selectedHostId.value, selectedNode.value)
        setupState.value = res.data
      } catch (e) {
        setupState.value = { state: 'unknown', message: e?.response?.data?.detail || 'request failed' }
      }
    }

    async function fetchMgrs() {
      if (!selectedHostId.value || !selectedNode.value) return
      mgrsError.value = ''
      try {
        const res = await api.storage.getCephMgrs(selectedHostId.value, selectedNode.value)
        cephMgrs.value = res.data || []
      } catch (e) {
        mgrsError.value = e?.response?.data?.detail || 'Failed to fetch managers'
        cephMgrs.value = []
      }
    }

    async function fetchFsData() {
      if (!selectedHostId.value || !selectedNode.value) return
      loadingFs.value = true
      fsError.value = ''
      try {
        const [mds, fs] = await Promise.all([
          api.storage.getCephMds(selectedHostId.value, selectedNode.value),
          api.storage.getCephFs(selectedHostId.value, selectedNode.value),
        ])
        cephMds.value = mds.data || []
        cephFs.value = fs.data || []
      } catch (e) {
        fsError.value = e?.response?.data?.detail || 'Failed to fetch CephFS / MDS'
        cephMds.value = []
        cephFs.value = []
      } finally {
        loadingFs.value = false
      }
    }

    async function fetchDisks() {
      loadingDisks.value = true
      disksError.value = ''
      try {
        const res = await api.storage.getCephDisks(selectedHostId.value, selectedNode.value)
        cephDisks.value = res.data || []
      } catch (e) {
        disksError.value = e?.response?.data?.detail || 'Failed to list disks'
        cephDisks.value = []
      } finally {
        loadingDisks.value = false
      }
    }

    async function refreshAll() {
      await Promise.all([fetchSetupState(), fetchStatus(), fetchOsds(), fetchPools(), fetchMons(), fetchMgrs(), fetchFsData()])
    }

    // Long operations return a Proxmox task UPID; the backend registers it so
    // it shows up in the global task bar.
    function reportResult(res, what) {
      if (res?.data?.upid) toast.info(`${what} started — follow it in the task bar`)
      else toast.success(`${what} done`)
    }

    function errorText(e, fallback) {
      const d = e?.response?.data?.detail
      return typeof d === 'string' ? d : fallback
    }

    function switchTab(id) {
      activeTab.value = id
    }

    function onHostChange() {
      selectedNode.value = ''
      setupState.value = null
      cephStatus.value = null
      cephOsds.value = null
      cephPools.value = []
      cephMons.value = []
      cephMgrs.value = []
      cephMds.value = []
      cephFs.value = []
      fetchNodes()
    }

    // ── Setup ─────────────────────────────────────────────────────────────────
    async function copyInstallCommand() {
      try {
        await copyToClipboard(installCmd.value)
        toast.success('Command copied')
      } catch {
        toast.error('Copy failed — select the command and copy it manually')
      }
    }

    async function initCeph() {
      if (initProblem.value) return
      busy.value = true
      try {
        const f = initForm.value
        const res = await api.storage.initCeph(selectedHostId.value, selectedNode.value, {
          network: f.network.trim(),
          cluster_network: f.cluster_network ? f.cluster_network.trim() : null,
          size: f.size || null,
          min_size: f.min_size || null,
        })
        reportResult(res, 'Ceph initialisation')
        await fetchSetupState()
      } catch (e) {
        toast.error(errorText(e, 'Initialisation failed'))
      } finally {
        busy.value = false
      }
    }

    // ── OSD create / destroy ──────────────────────────────────────────────────
    function openCreateOsd() {
      newOsd.value = { dev: '', db_dev: '', wal_dev: '', encrypted: false, crush_device_class: '' }
      showCreateOsd.value = true
      fetchDisks()
    }

    async function createOsd() {
      const o = newOsd.value
      if (!o.dev) return
      busy.value = true
      try {
        const res = await api.storage.createCephOsd(selectedHostId.value, selectedNode.value, {
          dev: o.dev,
          db_dev: o.db_dev || null,
          wal_dev: o.wal_dev || null,
          encrypted: !!o.encrypted,
          crush_device_class: o.crush_device_class.trim() || null,
        })
        reportResult(res, `OSD creation on ${o.dev}`)
        showCreateOsd.value = false
        setTimeout(fetchOsds, 5000)
      } catch (e) {
        toast.error(errorText(e, 'OSD creation failed'))
      } finally {
        busy.value = false
      }
    }

    function openDestroyOsd(osd) {
      osdToDestroy.value = osd
      destroyOsdConfirm.value = ''
      destroyOsdCleanup.value = false
      showDestroyOsd.value = true
    }

    async function destroyOsd() {
      const id = osdToDestroy.value?.osd
      if (destroyOsdProblem.value || destroyOsdConfirm.value !== `osd.${id}`) return
      busy.value = true
      try {
        const res = await api.storage.destroyCephOsd(selectedHostId.value, selectedNode.value, id,
          destroyOsdConfirm.value, destroyOsdCleanup.value)
        reportResult(res, `Destroying osd.${id}`)
        showDestroyOsd.value = false
        setTimeout(fetchOsds, 5000)
      } catch (e) {
        toast.error(errorText(e, 'OSD destroy failed'))
      } finally {
        busy.value = false
      }
    }

    // ── Monitors / managers / MDS ─────────────────────────────────────────────
    function nameOk(name) {
      return NAME_RE.test(name || '')
    }

    function openCreateDaemon(kind) {
      daemonCreate.value = { kind, name: selectedNode.value, mon_address: '', hotstandby: false }
    }

    async function createDaemon() {
      const d = daemonCreate.value
      if (!d || !nameOk(d.name)) return
      busy.value = true
      const h = selectedHostId.value
      const n = selectedNode.value
      try {
        let res
        if (d.kind === 'mon') res = await api.storage.createCephMon(h, n, d.name, d.mon_address ? { mon_address: d.mon_address.trim() } : {})
        else if (d.kind === 'mgr') res = await api.storage.createCephMgr(h, n, d.name)
        else res = await api.storage.createCephMds(h, n, d.name, { hotstandby: !!d.hotstandby })
        reportResult(res, `Creating ${daemonLabels[d.kind]} ${d.name}`)
        daemonCreate.value = null
        setTimeout(refreshAll, 5000)
      } catch (e) {
        toast.error(errorText(e, `Creating the ${daemonLabels[d.kind]} failed`))
      } finally {
        busy.value = false
      }
    }

    function openDestroyDaemon(kind, item) {
      const n = selectedNode.value
      let problem = null
      if (kind === 'mon') problem = monRemovalProblem(cephMons.value, item.name, n)
      else if (kind === 'mgr') problem = mgrRemovalProblem(cephMgrs.value, item.name, n)
      else problem = mdsRemovalProblem(cephMds.value, cephFs.value, item.name, n)
      daemonDestroy.value = { kind, name: item.name, problem }
    }

    async function destroyDaemon() {
      const d = daemonDestroy.value
      if (!d || d.problem) return
      busy.value = true
      const h = selectedHostId.value
      const n = selectedNode.value
      try {
        let res
        if (d.kind === 'mon') res = await api.storage.destroyCephMon(h, n, d.name)
        else if (d.kind === 'mgr') res = await api.storage.destroyCephMgr(h, n, d.name)
        else res = await api.storage.destroyCephMds(h, n, d.name)
        reportResult(res, `Removing ${daemonLabels[d.kind]} ${d.name}`)
        daemonDestroy.value = null
        setTimeout(refreshAll, 5000)
      } catch (e) {
        toast.error(errorText(e, `Removing the ${daemonLabels[d.kind]} failed`))
      } finally {
        busy.value = false
      }
    }

    // ── CephFS ────────────────────────────────────────────────────────────────
    function openCreateFs() {
      newFs.value = { name: cephFs.value.length ? '' : 'cephfs', pg_num: 128, add_storage: true }
      showCreateFs.value = true
    }

    async function createFs() {
      const f = newFs.value
      if (!nameOk(f.name)) return
      busy.value = true
      try {
        const res = await api.storage.createCephFs(selectedHostId.value, selectedNode.value, f.name, {
          pg_num: f.pg_num || null,
          add_storage: !!f.add_storage,
        })
        reportResult(res, `Creating CephFS ${f.name}`)
        showCreateFs.value = false
        setTimeout(fetchFsData, 5000)
      } catch (e) {
        toast.error(errorText(e, 'CephFS creation failed'))
      } finally {
        busy.value = false
      }
    }

    function openDestroyFs(fs) {
      fsToDestroy.value = fs
      destroyFsConfirm.value = ''
      destroyFsRemovePools.value = false
      destroyFsRemoveStorages.value = false
      showDestroyFs.value = true
    }

    async function destroyFs() {
      const name = fsToDestroy.value?.name
      if (!name || destroyFsConfirm.value !== name) return
      busy.value = true
      try {
        const res = await api.storage.destroyCephFs(selectedHostId.value, selectedNode.value, name, destroyFsConfirm.value, {
          remove_pools: destroyFsRemovePools.value,
          remove_storages: destroyFsRemoveStorages.value,
        })
        reportResult(res, `Destroying CephFS ${name}`)
        showDestroyFs.value = false
        setTimeout(fetchFsData, 5000)
      } catch (e) {
        toast.error(errorText(e, 'CephFS destroy failed'))
      } finally {
        busy.value = false
      }
    }

    function onNodeChange() {
      refreshAll()
    }

    // ── Pool actions ──────────────────────────────────────────────────────────
    function openCreatePool() {
      newPool.value = { name: '', type: 'replicated', size: 3, pg_num: 128 }
      showCreatePool.value = true
    }

    async function createPool() {
      if (!newPool.value.name) return
      creatingPool.value = true
      try {
        await api.storage.createCephPool(selectedHostId.value, selectedNode.value, {
          name: newPool.value.name,
          pg_num: newPool.value.pg_num,
          size: newPool.value.size,
        })
        toast.success(`Pool '${newPool.value.name}' created`)
        showCreatePool.value = false
        await fetchPools()
      } catch (e) {
        toast.error(e?.response?.data?.detail || 'Failed to create pool')
      } finally {
        creatingPool.value = false
      }
    }

    function confirmDeletePool(pool) {
      poolToDelete.value = pool
      deleteConfirmName.value = ''
      deletePoolRemoveStorages.value = false
      showDeletePool.value = true
    }

    async function deletePool() {
      if (!poolToDelete.value) return
      const name = poolToDelete.value.pool_name || poolToDelete.value.pool
      if (deleteConfirmName.value !== name) return
      deletingPool.value = true
      try {
        const res = await api.storage.deleteCephPool(selectedHostId.value, selectedNode.value, name,
          deleteConfirmName.value, { remove_storages: deletePoolRemoveStorages.value })
        reportResult(res, `Deleting pool '${name}'`)
        showDeletePool.value = false
        await fetchPools()
      } catch (e) {
        toast.error(e?.response?.data?.detail || 'Failed to delete pool')
      } finally {
        deletingPool.value = false
      }
    }

    // ── OSD actions ───────────────────────────────────────────────────────────
    function osdAction(osd, action) {
      pendingOsd.value = osd
      pendingAction.value = action
      showOsdAction.value = true
    }

    async function executeOsdAction() {
      if (!pendingOsd.value) return
      executingOsdAction.value = true
      try {
        const res = await api.storage.cephOsdAction(
          selectedHostId.value,
          selectedNode.value,
          pendingOsd.value.osd,
          pendingAction.value
        )
        reportResult(res, `osd.${pendingOsd.value.osd} ${pendingAction.value}`)
        showOsdAction.value = false
        await fetchOsds()
      } catch (e) {
        toast.error(errorText(e, 'OSD action failed'))
      } finally {
        executingOsdAction.value = false
      }
    }

    // ── Config editing (read-only display in this version) ────────────────────
    function startEdit(item) {
      editingKey.value = item.key
      editValue.value = String(item.value)
    }

    async function saveConfig(item) {
      toast.info('Config editing requires direct Ceph CLI access — not available via Proxmox API')
      editingKey.value = null
    }

    // ── Lifecycle ─────────────────────────────────────────────────────────────
    onMounted(() => {
      fetchHosts()
    })

    return {
      hosts, nodes, selectedHostId, selectedNode, loadingHosts, loadingNodes,
      activeTab, tabs,
      cephStatus, loadingStatus, statusError,
      cephOsds, loadingOsds, osdsError,
      cephPools, loadingPools, poolsError,
      cephMons, loadingMons, monsError,
      loading,
      healthStatus, healthClass, healthIcon, healthSummary, healthChecks,
      osdStats, monCount, pgCount, bytesTotal, bytesUsed, bytesAvail, usedPercent,
      flatOsds, osdHosts,
      configItems, editingKey, editValue,
      showCreatePool, creatingPool, newPool,
      showDeletePool, deletingPool, poolToDelete, deleteConfirmName,
      showOsdAction, executingOsdAction, pendingOsd, pendingAction,
      formatBytes, formatOps,
      refreshAll, switchTab, onHostChange, onNodeChange,
      openCreatePool, createPool, confirmDeletePool, deletePool,
      osdAction, executeOsdAction,
      startEdit, saveConfig,
      setupState, installVersion, installRepository, initForm, busy, installCmd, initProblem,
      cephReleases: CEPH_RELEASES, cephRepositories: CEPH_REPOSITORIES,
      fetchSetupState, copyInstallCommand, initCeph,
      cephMgrs, mgrsError, cephMds, cephFs, loadingFs, fsError,
      cephDisks, loadingDisks, disksError, eligibleDisks, auxDisks,
      showCreateOsd, newOsd, openCreateOsd, createOsd,
      showDestroyOsd, osdToDestroy, destroyOsdConfirm, destroyOsdCleanup, destroyOsdProblem, openDestroyOsd, destroyOsd,
      daemonLabels, daemonCreate, daemonDestroy, nameOk, openCreateDaemon, createDaemon, openDestroyDaemon, destroyDaemon,
      showCreateFs, newFs, openCreateFs, createFs,
      showDestroyFs, fsToDestroy, destroyFsConfirm, destroyFsRemovePools, destroyFsRemoveStorages, openDestroyFs, destroyFs,
      deletePoolRemoveStorages,
      osdDestroyProblem, monRemovalProblem, mgrRemovalProblem, mdsRemovalProblem,
    }
  }
}
</script>

<style scoped>
.ceph-manager {
  padding: 1.5rem;
  max-width: 1400px;
}

.page-header {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  margin-bottom: 1.5rem;
  gap: 1rem;
  flex-wrap: wrap;
}

.page-header h1 {
  margin: 0 0 0.25rem;
  font-size: 1.6rem;
  font-weight: 700;
}

.header-actions {
  display: flex;
  gap: 0.5rem;
  flex-wrap: wrap;
}

/* ── Selector card ── */
.selector-card {
  margin-bottom: 1rem;
}

.selector-row {
  display: flex;
  gap: 1rem;
  flex-wrap: wrap;
}

.selector-item {
  flex: 1;
  min-width: 220px;
}

/* ── Tab bar ── */
.tab-bar {
  display: flex;
  gap: 0;
  border-bottom: 2px solid var(--border-color, #e2e8f0);
  margin-bottom: 1.5rem;
  overflow-x: auto;
}

.tab-btn {
  padding: 0.6rem 1.2rem;
  border: none;
  background: none;
  cursor: pointer;
  font-size: 0.9rem;
  color: var(--text-muted, #718096);
  border-bottom: 2px solid transparent;
  margin-bottom: -2px;
  white-space: nowrap;
  transition: color 0.15s, border-color 0.15s;
}

.tab-btn:hover {
  color: var(--text-primary, #2d3748);
}

.tab-btn.active {
  color: #3b82f6;
  border-bottom-color: #3b82f6;
  font-weight: 600;
}

/* ── Cards ── */
.card {
  background: var(--card-bg, #fff);
  border: 1px solid var(--border-color, #e2e8f0);
  border-radius: 0.5rem;
  padding: 1rem 1.25rem;
  margin-bottom: 1rem;
}

.card-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 1rem;
  flex-wrap: wrap;
  gap: 0.5rem;
}

.card-header h2 {
  margin: 0;
  font-size: 1.1rem;
  font-weight: 600;
}

.card-subtitle {
  margin: -0.5rem 0 0.75rem;
  font-size: 0.85rem;
  color: var(--text-muted, #718096);
}

/* ── Health banner ── */
.health-banner {
  display: flex;
  align-items: flex-start;
  gap: 1rem;
  flex-wrap: wrap;
}

.health-ok { border-left: 4px solid #22c55e; }
.health-warn { border-left: 4px solid #f59e0b; }
.health-err { border-left: 4px solid #ef4444; }
.health-unknown { border-left: 4px solid #94a3b8; }

.health-main {
  display: flex;
  align-items: center;
  gap: 0.75rem;
}

.health-icon {
  font-size: 2rem;
}

.health-label {
  font-size: 0.75rem;
  text-transform: uppercase;
  letter-spacing: 0.06em;
  color: var(--text-muted, #718096);
  font-weight: 600;
}

.health-status {
  font-size: 1.4rem;
  font-weight: 700;
}

.health-summary {
  font-size: 0.9rem;
  color: var(--text-muted, #718096);
  flex: 1;
  padding-top: 0.25rem;
}

/* ── Stats grid ── */
.stats-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(140px, 1fr));
  gap: 0.75rem;
  margin-bottom: 1rem;
}

.stat-card {
  background: var(--card-bg, #fff);
  border: 1px solid var(--border-color, #e2e8f0);
  border-radius: 0.5rem;
  padding: 0.75rem 1rem;
  text-align: center;
}

.stat-label {
  font-size: 0.7rem;
  text-transform: uppercase;
  letter-spacing: 0.06em;
  color: var(--text-muted, #718096);
  font-weight: 600;
  margin-bottom: 0.35rem;
}

.stat-value {
  font-size: 1.5rem;
  font-weight: 700;
}

/* ── Usage bar ── */
.usage-bar-wrap {
  display: flex;
  align-items: center;
  gap: 0.75rem;
}

.usage-bar {
  flex: 1;
  height: 14px;
  background: var(--border-color, #e2e8f0);
  border-radius: 7px;
  overflow: hidden;
}

.usage-fill {
  height: 100%;
  border-radius: 7px;
  transition: width 0.4s ease;
}

.usage-fill-ok { background: #22c55e; }
.usage-fill-warn { background: #f59e0b; }
.usage-fill-danger { background: #ef4444; }

.usage-pct {
  font-size: 0.9rem;
  font-weight: 600;
  min-width: 3.5rem;
  text-align: right;
}

/* ── Health details ── */
.health-detail-row {
  display: flex;
  gap: 0.75rem;
  padding: 0.6rem 0;
  border-bottom: 1px solid var(--border-color, #e2e8f0);
  align-items: flex-start;
}

.health-detail-row:last-child { border-bottom: none; }

.hd-severity {
  font-size: 0.7rem;
  font-weight: 700;
  text-transform: uppercase;
  padding: 0.15rem 0.4rem;
  border-radius: 0.25rem;
  white-space: nowrap;
  min-width: 90px;
  text-align: center;
}

.health-detail-health_ok .hd-severity { background: #dcfce7; color: #166534; }
.health-detail-health_warn .hd-severity { background: #fef3c7; color: #92400e; }
.health-detail-health_err .hd-severity { background: #fee2e2; color: #991b1b; }

.hd-summary {
  font-weight: 500;
  font-size: 0.9rem;
}

.hd-detail {
  font-size: 0.8rem;
  color: var(--text-muted, #718096);
  margin-top: 0.2rem;
}

/* ── OSD tree ── */
.osd-tree {
  display: flex;
  flex-wrap: wrap;
  gap: 1rem;
}

.osd-host-block {
  border: 1px solid var(--border-color, #e2e8f0);
  border-radius: 0.5rem;
  padding: 0.75rem;
  min-width: 160px;
  flex: 1;
}

.osd-host-label {
  font-weight: 600;
  font-size: 0.9rem;
  margin-bottom: 0.5rem;
  display: flex;
  align-items: center;
  gap: 0.4rem;
}

.osd-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 0.35rem;
}

.osd-chip {
  font-size: 0.7rem;
  padding: 0.2rem 0.4rem;
  border-radius: 0.25rem;
  cursor: default;
  font-weight: 600;
}

.osd-chip-ok { background: #dcfce7; color: #166534; }
.osd-chip-down { background: #fee2e2; color: #991b1b; }
.osd-chip-out { background: #fef3c7; color: #92400e; }

/* ── Quorum ── */
.quorum-row {
  display: flex;
  flex-wrap: wrap;
  gap: 1rem;
  padding: 0.5rem 0;
}

.quorum-node {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 0.3rem;
  padding: 0.75rem 1.25rem;
  border-radius: 0.5rem;
  min-width: 100px;
  border: 2px solid transparent;
}

.quorum-ok {
  background: #f0fdf4;
  border-color: #22c55e;
}

.quorum-warn {
  background: #fefce8;
  border-color: #eab308;
}

.quorum-icon {
  font-size: 1.4rem;
  font-weight: 700;
}

.quorum-name {
  font-weight: 600;
  font-size: 0.9rem;
}

.quorum-rank {
  font-size: 0.75rem;
  color: var(--text-muted, #718096);
}

/* ── Config grid ── */
.config-grid {
  display: flex;
  flex-direction: column;
  gap: 0;
}

.config-row {
  display: flex;
  align-items: center;
  gap: 1rem;
  padding: 0.6rem 0;
  border-bottom: 1px solid var(--border-color, #e2e8f0);
  flex-wrap: wrap;
}

.config-row:last-child { border-bottom: none; }

.config-key {
  flex: 0 0 220px;
  font-size: 0.85rem;
  font-weight: 600;
  color: var(--text-muted, #718096);
}

.config-value {
  display: flex;
  align-items: center;
  gap: 0.5rem;
  flex: 1;
  flex-wrap: wrap;
}

.config-val-text {
  font-family: monospace;
  font-size: 0.9rem;
}

.config-input {
  max-width: 300px;
}

/* ── Table ── */
.table-wrap {
  overflow-x: auto;
}

.data-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 0.875rem;
}

.data-table th {
  text-align: left;
  padding: 0.5rem 0.75rem;
  border-bottom: 2px solid var(--border-color, #e2e8f0);
  font-size: 0.75rem;
  font-weight: 700;
  text-transform: uppercase;
  letter-spacing: 0.04em;
  color: var(--text-muted, #718096);
  white-space: nowrap;
}

.data-table td {
  padding: 0.6rem 0.75rem;
  border-bottom: 1px solid var(--border-color, #e2e8f0);
  vertical-align: middle;
}

.data-table tr:last-child td { border-bottom: none; }
.data-table tr:hover td { background: var(--row-hover, #f8fafc); }

/* ── Badges ── */
.badge {
  display: inline-block;
  padding: 0.15rem 0.5rem;
  border-radius: 9999px;
  font-size: 0.7rem;
  font-weight: 700;
  text-transform: uppercase;
  letter-spacing: 0.04em;
}

.badge-success { background: #dcfce7; color: #166534; }
.badge-danger { background: #fee2e2; color: #991b1b; }
.badge-warning { background: #fef3c7; color: #92400e; }
.badge-secondary { background: #e2e8f0; color: #475569; }

/* ── Buttons ── */
.btn {
  display: inline-flex;
  align-items: center;
  gap: 0.3rem;
  padding: 0.5rem 1rem;
  border: none;
  border-radius: 0.375rem;
  cursor: pointer;
  font-size: 0.875rem;
  font-weight: 500;
  transition: background 0.15s, opacity 0.15s;
}

.btn:disabled { opacity: 0.5; cursor: not-allowed; }
.btn-primary { background: #3b82f6; color: #fff; }
.btn-primary:hover:not(:disabled) { background: #2563eb; }
.btn-secondary { background: #e2e8f0; color: #475569; }
.btn-secondary:hover:not(:disabled) { background: #cbd5e1; }
.btn-danger { background: #ef4444; color: #fff; }
.btn-danger:hover:not(:disabled) { background: #dc2626; }
.btn-sm { padding: 0.35rem 0.75rem; font-size: 0.8rem; }
.btn-xs { padding: 0.2rem 0.5rem; font-size: 0.72rem; }

/* ── Action buttons group ── */
.action-btns {
  display: flex;
  gap: 0.25rem;
  flex-wrap: wrap;
}

/* ── Modal ── */
.modal-overlay {
  position: fixed;
  inset: 0;
  background: rgba(0, 0, 0, 0.5);
  display: flex;
  align-items: center;
  justify-content: center;
  z-index: 1000;
  padding: 1rem;
}

.modal-box {
  background: var(--card-bg, #fff);
  border-radius: 0.5rem;
  width: 100%;
  max-width: 500px;
  box-shadow: 0 20px 60px rgba(0,0,0,0.25);
  display: flex;
  flex-direction: column;
  max-height: 90vh;
  overflow: hidden;
}

.modal-box-sm { max-width: 400px; }

.modal-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  padding: 1rem 1.25rem;
  border-bottom: 1px solid var(--border-color, #e2e8f0);
}

.modal-header h3 { margin: 0; font-size: 1.1rem; }

.modal-close {
  background: none;
  border: none;
  font-size: 1.4rem;
  cursor: pointer;
  color: var(--text-muted, #718096);
  line-height: 1;
  padding: 0;
}

.modal-body {
  padding: 1.25rem;
  overflow-y: auto;
  flex: 1;
}

.modal-footer {
  display: flex;
  justify-content: flex-end;
  gap: 0.5rem;
  padding: 1rem 1.25rem;
  border-top: 1px solid var(--border-color, #e2e8f0);
}

/* ── Form ── */
.form-group { margin-bottom: 1rem; }
.form-label { display: block; font-size: 0.85rem; font-weight: 600; margin-bottom: 0.3rem; }
.required { color: #ef4444; }

.form-control {
  width: 100%;
  padding: 0.5rem 0.75rem;
  border: 1px solid var(--border-color, #e2e8f0);
  border-radius: 0.375rem;
  font-size: 0.875rem;
  background: var(--input-bg, #fff);
  color: var(--text-primary, #1a202c);
  box-sizing: border-box;
}

.form-control:focus {
  outline: none;
  border-color: #3b82f6;
  box-shadow: 0 0 0 3px rgba(59,130,246,0.15);
}

.form-control-sm { padding: 0.3rem 0.5rem; font-size: 0.8rem; }

/* ── States ── */
.loading-state, .empty-state, .error-state, .empty-placeholder {
  padding: 2rem;
  text-align: center;
  color: var(--text-muted, #718096);
}

.error-state { color: #ef4444; }

/* ── Setup / Ceph lifecycle ── */
.setup-card { border-left: 4px solid #3b82f6; }
.command-box {
  display: flex;
  align-items: center;
  gap: 0.75rem;
  padding: 0.6rem 0.75rem;
  background: var(--row-hover, #f8fafc);
  border: 1px solid var(--border-color, #e2e8f0);
  border-radius: 0.375rem;
  overflow-x: auto;
}
.command-box code { font-family: monospace; font-size: 0.9rem; white-space: nowrap; flex: 1; }
.check-label { display: flex; align-items: center; gap: 0.4rem; font-size: 0.85rem; margin: 0.4rem 0; }
.row-disabled td { opacity: 0.55; }
.modal-box-lg { max-width: 760px; }

/* ── Misc ── */
.text-muted { color: var(--text-muted, #718096); }
.text-success { color: #22c55e; }
.text-warning { color: #f59e0b; }
.text-danger { color: #ef4444; }
.text-small { font-size: 0.8rem; }
.text-mono { font-family: monospace; }
.ml-1 { margin-left: 0.25rem; }
.ml-2 { margin-left: 0.5rem; }
.mt-3 { margin-top: 0.75rem; }
.p-3 { padding: 0.75rem; }

@media (max-width: 640px) {
  .ceph-manager { padding: 1rem; }
  .stats-grid { grid-template-columns: repeat(2, 1fr); }
  .config-key { flex: 0 0 140px; }
}
</style>
