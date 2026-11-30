import { createRouter, createWebHistory } from 'vue-router'
import { useAuthStore } from '@/store/auth'

const router = createRouter({
  history: createWebHistory(),
  routes: [
    {
      path: '/login',
      name: 'Login',
      component: () => import('@/views/Login.vue'),
      meta: { requiresAuth: false }
    },
    {
      // Where the backend's OIDC callback sends the browser; the outcome is in
      // the URL fragment (#status=ok|2fa, #error=<code>). See app/api/oidc.py.
      path: '/login/oidc',
      name: 'OidcCallback',
      component: () => import('@/views/Login.vue'),
      meta: { requiresAuth: false }
    },
    {
      path: '/',
      name: 'Dashboard',
      component: () => import(/* webpackPrefetch: true */ '@/views/Dashboard.vue'),
      meta: { requiresAuth: true }
    },
    {
      path: '/datacenter',
      name: 'Datacenter',
      component: () => import('@/views/Datacenter.vue'),
      meta: { requiresAuth: true }
    },
    {
      path: '/vms',
      name: 'VirtualMachines',
      component: () => import(/* webpackPrefetch: true */ '@/views/VirtualMachines.vue'),
      meta: { requiresAuth: true }
    },
    {
      path: '/vms/create',
      name: 'CreateVM',
      component: () => import('@/views/CreateVM.vue'),
      meta: { requiresAuth: true, requiresOperator: true }
    },
    {
      path: '/deploy',
      name: 'Deploy',
      component: () => import('@/views/Deploy.vue'),
      meta: { requiresAuth: true, requiresOperator: true }
    },
    {
      path: '/import-vm',
      name: 'ImportVM',
      component: () => import('@/views/ImportVM.vue'),
      meta: { requiresAuth: true, requiresOperator: true }
    },
    {
      path: '/create-lxc',
      name: 'CreateLXC',
      component: () => import('@/views/CreateLXC.vue'),
      meta: { requiresAuth: true, requiresOperator: true }
    },
    {
      path: '/llm-deploy',
      name: 'DeployLLM',
      component: () => import('@/views/DeployLLM.vue'),
      meta: { requiresAuth: true, requiresOperator: true }
    },
    {
      path: '/vms/:id',
      name: 'VMDetails',
      component: () => import('@/views/VMDetails.vue'),
      meta: { requiresAuth: true }
    },
    {
      path: '/vm-management',
      name: 'VMManagement',
      component: () => import('@/views/VMManagement.vue'),
      meta: { requiresAuth: true, requiresOperator: true }
    },
    {
      path: '/proxmox',
      name: 'ProxmoxHosts',
      component: () => import('@/views/ProxmoxHosts.vue'),
      meta: { requiresAuth: true }
    },
    {
      path: '/federation',
      name: 'FederatedDashboard',
      component: () => import('@/views/FederatedDashboard.vue'),
      meta: { requiresAuth: true }
    },
    {
      path: '/proxmox/:hostId/nodes/:node',
      name: 'NodeDetail',
      component: () => import('@/views/NodeDetail.vue'),
      meta: { requiresAuth: true }
    },
    {
      path: '/proxmox/:hostId/nodes/:node/vms/:vmid',
      name: 'VMDetail',
      component: () => import('@/views/VMDetail.vue'),
      meta: { requiresAuth: true }
    },
    {
      path: '/migrate/:hostId/:node/:vmid',
      name: 'MigrationWizard',
      component: () => import('@/views/MigrationWizard.vue'),
      meta: { requiresAuth: true, requiresOperator: true }
    },
    {
      path: '/proxmox/:hostId/nodes/:node/containers/:vmid',
      name: 'ContainerDetail',
      component: () => import('@/views/ContainerDetail.vue'),
      meta: { requiresAuth: true }
    },
    {
      path: '/proxmox/:hostId/nodes/:node/tasks',
      name: 'NodeTasks',
      component: () => import('@/views/NodeTasks.vue'),
      meta: { requiresAuth: true }
    },
    {
      path: '/proxmox/:hostId/nodes/:node/storage',
      name: 'StorageBrowser',
      component: () => import('@/views/StorageBrowser.vue'),
      meta: { requiresAuth: true }
    },
    {
      path: '/proxmox/:hostId/cluster',
      name: 'Cluster',
      component: () => import('@/views/Cluster.vue'),
      meta: { requiresAuth: true }
    },
    {
      path: '/proxmox/:hostId/cluster/overview',
      name: 'ClusterOverview',
      component: () => import('@/views/ClusterOverview.vue'),
      meta: { requiresAuth: true }
    },
    {
      path: '/proxmox/:hostId/backup',
      name: 'BackupManager',
      component: () => import('@/views/BackupManager.vue'),
      meta: { requiresAuth: true }
    },
    {
      path: '/backup',
      name: 'Backup',
      component: () => import('@/views/Backup.vue'),
      meta: { requiresAuth: true }
    },
    {
      path: '/proxmox/:hostId/users',
      name: 'PveUsers',
      component: () => import('@/views/PveUsers.vue'),
      meta: { requiresAuth: true, requiresAdmin: true }
    },
    {
      path: '/pve-users',
      name: 'PVEUsers',
      component: () => import('@/views/PVEUsers.vue'),
      meta: { requiresAuth: true, requiresAdmin: true }
    },
    {
      path: '/proxmox/:hostId/pools',
      name: 'PvePools',
      component: () => import('@/views/PvePools.vue'),
      meta: { requiresAuth: true }
    },
    {
      path: '/proxmox/:hostId/firewall',
      name: 'PveFirewall',
      component: () => import('@/views/PveFirewall.vue'),
      meta: { requiresAuth: true, requiresAdmin: true }
    },
    {
      path: '/firewall-manager',
      name: 'FirewallManager',
      component: () => import('@/views/FirewallManager.vue'),
      meta: { requiresAuth: true }
    },
    {
      path: '/firewall-manager/:hostId',
      name: 'FirewallManagerHost',
      component: () => import('@/views/FirewallManager.vue'),
      meta: { requiresAuth: true }
    },
    {
      path: '/proxmox/:hostId/nodes/:node/console/:vmid',
      name: 'VMConsole',
      component: () => import('@/views/VMConsole.vue'),
      meta: { requiresAuth: true }
    },
    {
      path: '/proxmox/:hostId/:node/:vmid/console',
      name: 'Console',
      component: () => import('@/views/Console.vue'),
      meta: { requiresAuth: true, layout: 'fullscreen' }
    },
    {
      path: '/proxmox/:hostId/nodes/:node/terminal',
      name: 'NodeTerminal',
      component: () => import('@/views/NodeTerminal.vue'),
      meta: { requiresAuth: true, layout: 'fullscreen' }
    },
    {
      path: '/proxmox/:hostId/nodes/:node/lxc/:vmid/terminal',
      name: 'ContainerTerminal',
      component: () => import('@/views/NodeTerminal.vue'),
      meta: { requiresAuth: true, layout: 'fullscreen' }
    },
    {
      path: '/proxmox/:hostId/nodes/:node/lxc/:vmid',
      name: 'LxcContainerDetail',
      component: () => import('@/views/ContainerDetail.vue'),
      meta: { requiresAuth: true }
    },
    {
      path: '/terminal',
      name: 'TerminalBase',
      component: () => import('@/views/Terminal.vue'),
      meta: { requiresAuth: true, layout: 'fullscreen' }
    },
    {
      path: '/terminal/:hostId/:node/:type/:vmid',
      name: 'Terminal',
      component: () => import('@/views/Terminal.vue'),
      meta: { requiresAuth: true, layout: 'fullscreen' }
    },
    {
      path: '/images',
      name: 'Images',
      component: () => import('@/views/Images.vue'),
      meta: { requiresAuth: true }
    },
    {
      path: '/isos',
      redirect: '/iso-images'
    },
    {
      path: '/iso-images',
      name: 'ISOImages',
      component: () => import('@/views/ISOImages.vue'),
      meta: { requiresAuth: true }
    },
    {
      path: '/cloud-images',
      name: 'CloudImages',
      component: () => import('@/views/CloudImages.vue'),
      meta: { requiresAuth: true }
    },
    {
      path: '/cluster',
      name: 'ClusterStatus',
      component: () => import('@/views/ClusterStatus.vue'),
      meta: { requiresAuth: true }
    },
    {
      path: '/ha-management',
      name: 'HAManagement',
      component: () => import('@/views/HAManagement.vue'),
      meta: { requiresAuth: true, requiresAdmin: true }
    },
    {
      path: '/ha-wizard',
      name: 'HAFailoverWizard',
      component: () => import('@/views/HAFailoverWizard.vue'),
      meta: { requiresAuth: true, requiresAdmin: true }
    },
    {
      path: '/ha-zfs-wizard',
      name: 'HAZfsWizard',
      component: () => import('@/views/HAZfsWizard.vue'),
      meta: { requiresAuth: true, requiresAdmin: true }
    },
    {
      path: '/users',
      name: 'Users',
      component: () => import('@/views/Users.vue'),
      meta: { requiresAuth: true, requiresAdmin: true }
    },
    {
      path: '/audit-log',
      name: 'AuditLog',
      component: () => import('@/views/AuditLog.vue'),
      meta: { requiresAuth: true, requiresAdmin: true }
    },
    {
      path: '/profile',
      name: 'Profile',
      component: () => import('@/views/Profile.vue'),
      meta: { requiresAuth: true }
    },
    {
      path: '/settings',
      name: 'Settings',
      component: () => import('@/views/Settings.vue'),
      meta: { requiresAuth: true }
    },
    {
      path: '/documentation',
      name: 'Documentation',
      component: () => import('@/views/Documentation.vue'),
      meta: { requiresAuth: true }
    },
    {
      path: '/about',
      name: 'About',
      component: () => import('@/views/About.vue'),
      meta: { requiresAuth: true }
    },
    {
      path: '/bug-report',
      name: 'BugReport',
      component: () => import('@/views/BugReport.vue'),
      meta: { requiresAuth: true }
    },
    {
      path: '/support',
      name: 'Support',
      component: () => import('@/views/Support.vue'),
      meta: { requiresAuth: true }
    },
    {
      path: '/linux-vms',
      name: 'LinuxVMManagement',
      component: () => import('@/views/LinuxVMManagement.vue'),
      meta: { requiresAuth: true, requiresAdmin: true }
    },
    {
      path: '/security',
      name: 'Security',
      component: () => import('@/views/Security.vue'),
      meta: { requiresAuth: true, requiresAdmin: true }
    },
    {
      path: '/idrac',
      name: 'IDracManagement',
      component: () => import('@/views/IDracManagement.vue'),
      meta: { requiresAuth: true, requiresOperator: true }
    },
    {
      path: '/power-cost',
      name: 'PowerCost',
      component: () => import('@/views/PowerCost.vue'),
      meta: { requiresAuth: true }
    },
    {
      path: '/topology',
      name: 'Topology',
      component: () => import('@/views/Topology.vue'),
      meta: { requiresAuth: true }
    },
    {
      path: '/proxmox/:hostId/nodes/:node/:vmid',
      name: 'VMDetailDirect',
      component: () => import('@/views/VMDetail.vue'),
      meta: { requiresAuth: true }
    },
    {
      path: '/proxmox/:hostId/storage',
      name: 'StorageBrowserHost',
      component: () => import('@/views/StorageBrowser.vue'),
      meta: { requiresAuth: true }
    },
    {
      path: '/proxmox/:hostId/tasks',
      name: 'HostTasks',
      component: () => import('@/views/Tasks.vue'),
      meta: { requiresAuth: true }
    },
    {
      path: '/tasks',
      name: 'Tasks',
      component: () => import('@/views/Tasks.vue'),
      meta: { requiresAuth: true }
    },
    {
      path: '/replication',
      name: 'ReplicationManager',
      component: () => import('@/views/ReplicationManager.vue'),
      meta: { requiresAuth: true, requiresOperator: true }
    },
    {
      path: '/containers',
      name: 'Containers',
      component: () => import(/* webpackPrefetch: true */ '@/views/Containers.vue'),
      meta: { requiresAuth: true }
    },
    {
      path: '/templates',
      name: 'Templates',
      component: () => import('@/views/Templates.vue'),
      meta: { requiresAuth: true }
    },
    {
      path: '/cloud-init',
      name: 'CloudInitEditor',
      component: () => import('@/views/CloudInitEditor.vue'),
      meta: { requiresAuth: true, requiresOperator: true }
    },
    {
      path: '/cloudinit/:hostId/:node/:vmid',
      name: 'CloudInitEditorDirect',
      component: () => import('@/views/CloudInitEditor.vue'),
      meta: { requiresAuth: true, requiresOperator: true }
    },
    {
      path: '/create-pve-vm',
      name: 'CreatePVEVM',
      component: () => import('@/views/CreatePVEVM.vue'),
      meta: { requiresAuth: true, requiresOperator: true }
    },
    {
      path: '/system-logs',
      name: 'SystemLogs',
      component: () => import('@/views/SystemLogs.vue'),
      meta: { requiresAuth: true, requiresAdmin: true }
    },
    {
      path: '/system-health',
      name: 'SystemHealth',
      component: () => import('@/views/SystemHealth.vue'),
      meta: { requiresAuth: true, requiresAdmin: true }
    },
    {
      path: '/network',
      name: 'NetworkManagement',
      component: () => import('@/views/NetworkManagement.vue'),
      meta: { requiresAuth: true, requiresOperator: true }
    },
    {
      path: '/sdn',
      name: 'SDNManagement',
      component: () => import('@/views/SDNManagement.vue'),
      meta: { requiresAuth: true, requiresAdmin: true }
    },
    {
      path: '/pools',
      name: 'ResourcePools',
      component: () => import('@/views/ResourcePools.vue'),
      meta: { requiresAuth: true, requiresAdmin: true }
    },
    {
      path: '/storage-management',
      name: 'StorageManagement',
      component: () => import('@/views/StorageManagement.vue'),
      meta: { requiresAuth: true, requiresAdmin: true }
    },
    {
      path: '/ceph',
      name: 'CephManager',
      component: () => import('@/views/CephManager.vue'),
      meta: { requiresAuth: true, requiresAdmin: true }
    },
    {
      path: '/node-monitor',
      name: 'NodeMonitor',
      component: () => import('@/views/NodeMonitor.vue'),
      meta: { requiresAuth: true }
    },
    {
      path: '/monitor/:hostId/:node',
      name: 'NodeMonitorDirect',
      component: () => import('@/views/NodeMonitor.vue'),
      meta: { requiresAuth: true }
    },
    {
      path: '/api-explorer',
      name: 'ApiExplorer',
      component: () => import('@/views/ApiExplorer.vue'),
      meta: { requiresAuth: true, requiresAdmin: true }
    },
    {
      path: '/integrations',
      name: 'Integrations',
      component: () => import('@/views/Integrations.vue'),
      meta: { requiresAuth: true, requiresAdmin: true }
    },
    {
      path: '/pbs-management',
      name: 'PBSManagement',
      component: () => import('@/views/PBSManagement.vue'),
      meta: { requiresAuth: true, requiresAdmin: true }
    },
    {
      path: '/updates',
      name: 'Updates',
      component: () => import('@/views/Updates.vue'),
      meta: { requiresAuth: true, requiresAdmin: true }
    },
    {
      path: '/snapshots',
      name: 'SnapshotManager',
      component: () => import('@/views/SnapshotManager.vue'),
      meta: { requiresAuth: true }
    },
    {
      path: '/vm-groups',
      name: 'VMGroups',
      component: () => import('@/views/VMGroups.vue'),
      meta: { requiresAuth: true, requiresOperator: true }
    },
    {
      path: '/bulk-ops',
      name: 'BulkOperations',
      component: () => import('@/views/BulkOperations.vue'),
      meta: { requiresAuth: true, requiresOperator: true }
    },
    {
      path: '/vm-search',
      name: 'VMSearch',
      component: () => import('@/views/VMSearch.vue'),
      meta: { requiresAuth: true }
    },
    {
      path: '/alerts',
      name: 'AlertRules',
      component: () => import('@/views/AlertRules.vue'),
      meta: { requiresAuth: true, requiresAdmin: true }
    },
    {
      path: '/analysis',
      name: 'Analysis',
      component: () => import('@/views/Analysis.vue'),
      meta: { requiresAuth: true }
    },
    {
      path: '/ai-reports',
      name: 'AIReports',
      component: () => import('@/views/AIReports.vue'),
      meta: { requiresAuth: true }
    },
    {
      path: '/ai-reports/settings',
      name: 'AIReportsSettings',
      component: () => import('@/views/AIReportsSettings.vue'),
      meta: { requiresAuth: true, requiresAdmin: true }
    },
    {
      path: '/ai-reports/:id',
      name: 'AIReportDetail',
      component: () => import('@/views/AIReportDetail.vue'),
      meta: { requiresAuth: true }
    },
    {
      path: '/notifications',
      name: 'NotificationCenter',
      component: () => import('@/views/NotificationCenter.vue'),
      meta: { requiresAuth: true }
    },
    {
      path: '/time-sync',
      name: 'TimeSync',
      component: () => import('@/views/TimeSync.vue'),
      meta: { requiresAuth: true, requiresOperator: true }
    },
    {
      path: '/:pathMatch(.*)*',
      name: 'NotFound',
      component: () => import('@/views/NotFound.vue')
    }
  ]
})

// Navigation guard
router.beforeEach(async (to, from, next) => {
  const authStore = useAuthStore()

  // Initialize auth if not already done
  if (!authStore.isAuthenticated && !authStore.initialized) {
    await authStore.initializeAuth()
  }

  if (to.meta.requiresAuth && !authStore.isAuthenticated) {
    next('/login')
  } else if (to.path === '/login' && authStore.isAuthenticated) {
    next('/')
  } else if (authStore.isAuthenticated && authStore.user?.totp_required &&
             !authStore.user?.totp_enabled && to.path !== '/profile') {
    // Mandatory 2FA not set up yet — the backend refuses everything else.
    next('/profile')
  } else if (to.meta.requiresAdmin && !authStore.isAdmin) {
    next('/')
  } else if (to.meta.requiresOperator && !authStore.isOperator) {
    next('/')
  } else {
    next()
  }
})

export default router
