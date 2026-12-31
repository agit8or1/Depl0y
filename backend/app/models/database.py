"""
Database models for Depl0y
"""
from sqlalchemy import event
from sqlalchemy import Boolean, Column, Integer, String, DateTime, Float, ForeignKey, Text, Enum, JSON, UniqueConstraint, Index
from sqlalchemy.orm import declarative_base
from sqlalchemy.orm import relationship, synonym
import enum
from app.core.secret_store import SECRET_SETTINGS, EncryptedString, seal, unseal
from app.core.timeutil import utcnow

Base = declarative_base()


class UserRole(str, enum.Enum):
    """User role enumeration"""
    ADMIN = "admin"
    OPERATOR = "operator"
    VIEWER = "viewer"


class VMStatus(str, enum.Enum):
    """VM status enumeration"""
    CREATING = "creating"
    RUNNING = "running"
    STOPPED = "stopped"
    ERROR = "error"
    DELETING = "deleting"


class OSType(str, enum.Enum):
    """Operating system type"""
    # Linux Server
    UBUNTU = "ubuntu"
    DEBIAN = "debian"
    CENTOS = "centos"
    ROCKY = "rocky"
    ALMA = "alma"

    # Windows
    WINDOWS_SERVER_2016 = "windows_server_2016"
    WINDOWS_SERVER_2019 = "windows_server_2019"
    WINDOWS_SERVER_2022 = "windows_server_2022"
    WINDOWS_10 = "windows_10"
    WINDOWS_11 = "windows_11"

    # Firewalls
    PFSENSE = "pfsense"
    OPNSENSE = "opnsense"
    SOPHOS = "sophos"
    FORTINET = "fortinet"
    VYOS = "vyos"

    # Other
    FREEBSD = "freebsd"
    TRUENAS = "truenas"
    PROXMOX = "proxmox"
    ESXI = "esxi"
    OTHER = "other"


class User(Base):
    """User model"""
    __tablename__ = "users"

    id = Column(Integer, primary_key=True, index=True)
    username = Column(String(100), unique=True, index=True, nullable=False)
    email = Column(String(255), unique=True, index=True, nullable=False)
    hashed_password = Column(String(255), nullable=False)
    role = Column(Enum(UserRole), default=UserRole.VIEWER, nullable=False)
    is_active = Column(Boolean, default=True, nullable=False)
    totp_secret = Column(EncryptedString(255), nullable=True)  # For 2FA
    totp_pending_secret = Column(EncryptedString(255), nullable=True)  # set up but not confirmed yet
    totp_enabled = Column(Boolean, default=False, nullable=False)
    created_at = Column(DateTime, default=utcnow, nullable=False)
    updated_at = Column(DateTime, default=utcnow, onupdate=utcnow, nullable=False)
    last_login = Column(DateTime, nullable=True)
    token_version = Column(Integer, default=0, nullable=False)

    # Relationships
    vms = relationship("VirtualMachine", back_populates="created_by_user")
    audit_logs = relationship("AuditLog", back_populates="user")
    # Deleted with the user, so a later account that reuses the id never
    # inherits someone else's single sign-on identity.
    oidc_identities = relationship("UserOidcIdentity", back_populates="user",
                                   cascade="all, delete-orphan")


class UserOidcIdentity(Base):
    """An OpenID Connect identity (issuer + subject) linked to an existing
    Depl0y user. Single sign-on only ever logs in users that have one of these
    rows; there is no automatic account creation."""
    __tablename__ = "user_oidc_identities"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    issuer = Column(String(512), nullable=False)
    subject = Column(String(255), nullable=False)
    email = Column(String(255), nullable=True)  # as asserted when linked; informational
    linked_via = Column(String(20), nullable=False, default="email")  # how the first link was made
    created_at = Column(DateTime, default=utcnow, nullable=False)
    last_login = Column(DateTime, nullable=True)

    user = relationship("User", back_populates="oidc_identities")

    __table_args__ = (
        UniqueConstraint("issuer", "subject", name="uq_oidc_issuer_subject"),
        UniqueConstraint("user_id", "issuer", name="uq_oidc_user_issuer"),
    )


class ProxmoxHost(Base):
    """Proxmox VE host configuration"""
    __tablename__ = "proxmox_hosts"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(100), unique=True, nullable=False)
    hostname = Column(String(255), nullable=False)
    port = Column(Integer, default=8006, nullable=False)
    username = Column(String(100), nullable=False)
    password = Column(String(255), nullable=True)  # Encrypted (optional if using token)
    api_token_id = Column(String(100), nullable=True)  # e.g., "root@pam!mytoken"
    api_token_secret = Column(String(255), nullable=True)  # Encrypted API token secret
    verify_ssl = Column(Boolean, default=False, nullable=False)
    is_active = Column(Boolean, default=True, nullable=False)
    last_poll = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=utcnow, nullable=False)
    updated_at = Column(DateTime, default=utcnow, onupdate=utcnow, nullable=False)

    # Geographic location for federation map
    latitude = Column(Float, nullable=True)
    longitude = Column(Float, nullable=True)

    # Notes
    notes = Column(Text, nullable=True)

    # iDRAC / iLO out-of-band management
    idrac_hostname = Column(String(255), nullable=True)
    idrac_port = Column(Integer, default=443, nullable=True)
    idrac_username = Column(String(100), nullable=True)
    idrac_password = Column(String(255), nullable=True)  # Encrypted
    idrac_type = Column(String(20), nullable=True)  # "idrac", "ilo", or None
    idrac_use_ssh = Column(Boolean, default=False, nullable=True)

    # Relationships
    nodes = relationship("ProxmoxNode", back_populates="host", cascade="all, delete-orphan")
    vms = relationship("VirtualMachine", back_populates="proxmox_host")


class ProxmoxNode(Base):
    """Proxmox node (hypervisor) information"""
    __tablename__ = "proxmox_nodes"

    id = Column(Integer, primary_key=True, index=True)
    host_id = Column(Integer, ForeignKey("proxmox_hosts.id"), nullable=False)
    node_name = Column(String(100), nullable=False)
    status = Column(String(50), nullable=True)
    cpu_cores = Column(Integer, nullable=True)
    cpu_usage = Column(Integer, nullable=True)  # Percentage
    memory_total = Column(Integer, nullable=True)  # Bytes
    memory_used = Column(Integer, nullable=True)  # Bytes
    disk_total = Column(Integer, nullable=True)  # Bytes
    disk_used = Column(Integer, nullable=True)  # Bytes
    uptime = Column(Integer, nullable=True)  # Seconds
    vm_count = Column(Integer, default=0, nullable=True)   # Number of QEMU VMs on this node
    lxc_count = Column(Integer, default=0, nullable=True)  # Number of LXC containers on this node
    last_updated = Column(DateTime, default=utcnow, nullable=False)

    # iDRAC / iLO out-of-band management per physical node
    idrac_hostname = Column(String(255), nullable=True)
    idrac_port = Column(Integer, default=443, nullable=True)
    idrac_username = Column(String(100), nullable=True)
    idrac_password = Column(String(255), nullable=True)  # Encrypted
    idrac_type = Column(String(20), nullable=True)  # "idrac", "ilo", or None
    idrac_use_ssh = Column(Boolean, default=False, nullable=True)

    # Notes
    notes = Column(Text, nullable=True)

    # Relationships
    host = relationship("ProxmoxHost", back_populates="nodes")
    vms = relationship("VirtualMachine", back_populates="node")


class ISOImage(Base):
    """ISO image storage"""
    __tablename__ = "iso_images"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(255), nullable=False)
    filename = Column(String(255), unique=True, nullable=False)
    os_type = Column(Enum(OSType), nullable=False)
    version = Column(String(50), nullable=True)
    architecture = Column(String(20), default="amd64", nullable=False)
    file_size = Column(Integer, nullable=True)  # Bytes
    checksum = Column(String(64), nullable=True)  # SHA256
    storage_path = Column(String(500), nullable=False)
    uploaded_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime, default=utcnow, nullable=False)
    is_available = Column(Boolean, default=True, nullable=False)

    # Relationships
    vms = relationship("VirtualMachine", back_populates="iso_image")


class CloudImage(Base):
    """Cloud image storage for pre-installed VM images"""
    __tablename__ = "cloud_images"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(255), nullable=False)
    filename = Column(String(255), unique=True, nullable=False)
    os_type = Column(String(50), nullable=False)  # Store as string to avoid enum issues
    version = Column(String(50), nullable=True)
    architecture = Column(String(20), default="amd64", nullable=False)
    file_size = Column(Integer, nullable=True)  # Bytes
    checksum = Column(String(64), nullable=True)  # SHA256
    download_url = Column(String(500), nullable=False)  # Where to download from
    storage_path = Column(String(500), nullable=True)  # Local path once downloaded
    is_downloaded = Column(Boolean, default=False, nullable=False)
    download_progress = Column(Integer, default=0, nullable=False)  # Percentage
    download_status = Column(String(50), default="pending", nullable=False)  # pending, downloading, completed, error
    created_at = Column(DateTime, default=utcnow, nullable=False)
    is_available = Column(Boolean, default=True, nullable=False)

    # Relationships
    vms = relationship("VirtualMachine", back_populates="cloud_image")


class VirtualMachine(Base):
    """Virtual machine deployment records"""
    __tablename__ = "virtual_machines"

    id = Column(Integer, primary_key=True, index=True)
    vmid = Column(Integer, nullable=True)  # Proxmox VMID
    name = Column(String(255), nullable=False)
    hostname = Column(String(255), nullable=False)

    # Proxmox references
    proxmox_host_id = Column(Integer, ForeignKey("proxmox_hosts.id"), nullable=False)
    node_id = Column(Integer, ForeignKey("proxmox_nodes.id"), nullable=True)
    iso_id = Column(Integer, ForeignKey("iso_images.id"), nullable=True)
    cloud_image_id = Column(Integer, ForeignKey("cloud_images.id"), nullable=True)

    # VM specifications
    os_type = Column(Enum(OSType), nullable=False)
    cpu_sockets = Column(Integer, default=1, nullable=False)
    cpu_cores = Column(Integer, nullable=False)
    cpu_type = Column(String(100), default="host", nullable=True)  # CPU type: host, qemu64, kvm64, etc.
    cpu_flags = Column(String(500), nullable=True)  # Additional CPU flags
    cpu_limit = Column(Integer, nullable=True)  # CPU usage limit (0 = unlimited)
    cpu_units = Column(Integer, default=1024, nullable=True)  # CPU weight for scheduler
    numa_enabled = Column(Boolean, default=False, nullable=False)  # NUMA support
    memory = Column(Integer, nullable=False)  # MB
    balloon = Column(Integer, nullable=True)  # Balloon device (0 = disabled, MB)
    shares = Column(Integer, nullable=True)  # Memory shares for scheduler
    disk_size = Column(Integer, nullable=False)  # GB
    storage = Column(String(100), nullable=True)  # Storage pool name for VM disks
    iso_storage = Column(String(100), nullable=True)  # Storage pool name for ISO files
    scsihw = Column(String(50), default="virtio-scsi-pci", nullable=True)  # SCSI controller type

    # Hardware options
    bios_type = Column(String(20), default="seabios", nullable=False)  # seabios or ovmf (UEFI)
    machine_type = Column(String(50), default="pc", nullable=True)  # pc, q35, etc.
    vga_type = Column(String(50), default="std", nullable=False)  # std, virtio, qxl, vmware, cirrus
    boot_order = Column(String(100), default="cdn", nullable=False)  # c=disk, d=cdrom, n=network
    onboot = Column(Boolean, default=True, nullable=False)  # Start VM at boot
    tablet = Column(Boolean, default=True, nullable=False)  # Enable tablet pointer device
    hotplug = Column(String(200), nullable=True)  # Hotplug options: disk,network,usb,memory,cpu
    protection = Column(Boolean, default=False, nullable=False)  # Prevent accidental deletion
    startup_order = Column(Integer, nullable=True)  # Startup order
    startup_up = Column(Integer, nullable=True)  # Startup delay in seconds
    startup_down = Column(Integer, nullable=True)  # Shutdown timeout in seconds
    kvm = Column(Boolean, default=True, nullable=False)  # Enable KVM hardware virtualization
    acpi = Column(Boolean, default=True, nullable=False)  # Enable ACPI
    agent_enabled = Column(Boolean, default=True, nullable=False)  # QEMU guest agent
    description = Column(Text, nullable=True)  # VM description
    tags = Column(String(500), nullable=True)  # VM tags (semicolon-separated)
    # Set by services/vm_reconcile.py when the VM no longer exists in Proxmox.
    missing_since = Column(DateTime, nullable=True)

    # Network configuration
    network_bridge = Column(String(100), nullable=True)  # Primary network bridge
    network_interfaces = Column(JSON, nullable=True)  # Additional network interfaces as JSON array
    ip_address = Column(String(45), nullable=True)  # IPv4/IPv6
    gateway = Column(String(45), nullable=True)
    netmask = Column(String(45), nullable=True)
    dns_servers = Column(String(255), nullable=True)

    # Credentials (encrypted)
    username = Column(String(100), nullable=False)
    password = Column(String(255), nullable=False)
    ssh_key = Column(Text, nullable=True)

    # Status and metadata
    status = Column(Enum(VMStatus), default=VMStatus.CREATING, nullable=False)
    status_message = Column(String(500), nullable=True)  # Real-time progress message
    cloud_init_config = Column(JSON, nullable=True)
    error_message = Column(Text, nullable=True)

    # Timestamps
    created_at = Column(DateTime, default=utcnow, nullable=False)
    deployed_at = Column(DateTime, nullable=True)
    last_updated = Column(DateTime, default=utcnow, onupdate=utcnow, nullable=False)

    # User reference
    created_by = Column(Integer, ForeignKey("users.id"), nullable=False)

    # Relationships
    created_by_user = relationship("User", back_populates="vms")
    proxmox_host = relationship("ProxmoxHost", back_populates="vms")
    node = relationship("ProxmoxNode", back_populates="vms")
    iso_image = relationship("ISOImage", back_populates="vms")
    cloud_image = relationship("CloudImage", back_populates="vms")
    update_logs = relationship("UpdateLog", back_populates="vm", cascade="all, delete-orphan")


class UpdateLog(Base):
    """Update history for VMs"""
    __tablename__ = "update_logs"

    id = Column(Integer, primary_key=True, index=True)
    vm_id = Column(Integer, ForeignKey("virtual_machines.id"), nullable=False)
    initiated_by = Column(Integer, ForeignKey("users.id"), nullable=False)
    status = Column(String(50), nullable=False)  # pending, running, completed, failed
    packages_updated = Column(Integer, default=0, nullable=False)
    output = Column(Text, nullable=True)
    error_message = Column(Text, nullable=True)
    started_at = Column(DateTime, default=utcnow, nullable=False)
    completed_at = Column(DateTime, nullable=True)

    # Relationships
    vm = relationship("VirtualMachine", back_populates="update_logs")


class AuditLog(Base):
    """Audit log for tracking user actions"""
    __tablename__ = "audit_logs"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    action = Column(String(100), nullable=False)
    resource_type = Column(String(50), nullable=True)
    resource_id = Column(Integer, nullable=True)
    details = Column(JSON, nullable=True)
    ip_address = Column(String(45), nullable=True)
    user_agent = Column(String(500), nullable=True)
    request_body = Column(Text, nullable=True)      # JSON string of request body
    response_status = Column(Integer, nullable=True) # HTTP status code
    duration_ms = Column(Integer, nullable=True)     # Request duration in ms
    http_method = Column(String(10), nullable=True)  # GET, POST, PUT, DELETE, etc.
    request_path = Column(String(500), nullable=True) # URL path
    success = Column(Boolean, default=True, nullable=True)  # Whether the action succeeded
    timestamp = Column(DateTime, default=utcnow, nullable=False)

    # Relationships
    user = relationship("User", back_populates="audit_logs")

class SystemSettings(Base):
    """System-wide settings and configuration"""
    __tablename__ = "system_settings"

    id = Column(Integer, primary_key=True, index=True)
    key = Column(String(100), unique=True, nullable=False, index=True)
    stored_value = Column("value", Text, nullable=False)      # encrypted for SECRET_SETTINGS
    description = Column(Text, nullable=True)
    updated_at = Column(DateTime, default=utcnow, onupdate=utcnow, nullable=False)

    def _get_value(self):
        return unseal(self.stored_value) if self.stored_value else self.stored_value

    def _set_value(self, value):
        self.stored_value = value

    value = synonym("stored_value", descriptor=property(_get_value, _set_value))


@event.listens_for(SystemSettings, "before_insert")
@event.listens_for(SystemSettings, "before_update")
def _encrypt_secret_setting(mapper, connection, row):
    if row.key in SECRET_SETTINGS and row.stored_value:
        row.stored_value = seal(row.stored_value)


class ScanType(str, enum.Enum):
    """VM scan type enumeration"""
    OS_UPDATES = "os_updates"
    SECURITY = "security"
    DEPENDENCIES = "dependencies"
    AI_ANALYSIS = "ai_analysis"


class ScanStatus(str, enum.Enum):
    """VM scan status enumeration"""
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"


class ScanSeverity(str, enum.Enum):
    """VM scan severity enumeration"""
    INFO = "info"
    WARNING = "warning"
    CRITICAL = "critical"


class VmAgent(Base):
    """Push agent installed on managed Linux VMs"""
    __tablename__ = "vm_agents"

    id = Column(Integer, primary_key=True, index=True)
    vm_id = Column(Integer, ForeignKey("virtual_machines.id"), nullable=True)
    # SHA-256 of the agent's token; the column kept its old name
    token_hash = Column("token", String(64), unique=True, nullable=False, index=True)
    hostname = Column(String(255), nullable=True)
    os_info = Column(String(255), nullable=True)
    agent_version = Column(String(50), nullable=True)
    enabled = Column(Boolean, default=True, nullable=False)
    last_seen = Column(DateTime, nullable=True)
    registered_at = Column(DateTime, default=utcnow, nullable=False)
    # Remediation (allow-listed actions pulled by the agent). Off until an
    # admin enables it for this agent.
    remediation_enabled = Column(Boolean, default=False, nullable=False)
    last_poll_at = Column(DateTime, nullable=True)

    # Relationships
    vm = relationship("VirtualMachine")
    scan_results = relationship("VmScanResult", back_populates="agent", cascade="all, delete-orphan")
    actions = relationship("VmAgentAction", back_populates="agent", cascade="all, delete-orphan")


class VmAgentAction(Base):
    """One remediation action an admin queued for an agent. The action is a
    fixed allow-list value (see app.api.vm_agent.validate_action); the agent
    pulls it once, runs it and reports the outcome."""
    __tablename__ = "vm_agent_actions"

    id = Column(Integer, primary_key=True, index=True)
    agent_id = Column(Integer, ForeignKey("vm_agents.id", ondelete="CASCADE"), nullable=False, index=True)
    action = Column(String(160), nullable=False)
    # queued | dispatched | succeeded | failed | rejected | cancelled
    status = Column(String(16), nullable=False, default="queued")
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime, default=utcnow, nullable=False)
    expires_at = Column(DateTime, nullable=False)
    dispatched_at = Column(DateTime, nullable=True)
    completed_at = Column(DateTime, nullable=True)
    exit_code = Column(Integer, nullable=True)
    output = Column(Text, nullable=True)

    agent = relationship("VmAgent", back_populates="actions")


class VmAgentEnrollment(Base):
    """One-time, short-lived token an administrator issues so one VM can
    register its agent. Only the SHA-256 of the token is stored."""
    __tablename__ = "vm_agent_enrollments"

    id = Column(Integer, primary_key=True, index=True)
    token_hash = Column(String(64), unique=True, nullable=False, index=True)
    vm_id = Column(Integer, ForeignKey("virtual_machines.id"), nullable=False)
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime, default=utcnow, nullable=False)
    expires_at = Column(DateTime, nullable=False)
    used_at = Column(DateTime, nullable=True)
    agent_id = Column(Integer, ForeignKey("vm_agents.id", ondelete="SET NULL"), nullable=True)


class SshHostKey(Base):
    """SSH server key seen for a managed host. Only `approved` keys are
    trusted; a different key shows up as `pending` until an admin approves it."""
    __tablename__ = "ssh_host_keys"

    id = Column(Integer, primary_key=True, index=True)
    host = Column(String(255), nullable=False)
    port = Column(Integer, nullable=False, default=22)
    key_type = Column(String(64), nullable=False)
    key_b64 = Column(Text, nullable=False)
    fingerprint = Column(String(100), nullable=False)  # "SHA256:..."
    status = Column(String(16), nullable=False, default="pending")  # approved | pending
    first_seen = Column(DateTime, default=utcnow, nullable=False)
    last_seen = Column(DateTime, default=utcnow, nullable=False)
    approved_at = Column(DateTime, nullable=True)
    approved_by = Column(Integer, ForeignKey("users.id"), nullable=True)  # NULL + approved = trusted on first use

    __table_args__ = (
        UniqueConstraint("host", "port", "key_type", "fingerprint", name="uq_ssh_host_key"),
        Index("ix_ssh_host_keys_host_port", "host", "port"),
    )


class TlsCertificate(Base):
    """TLS identity of a managed host (Proxmox, PBS, BMC) reached without
    system-CA verification. One `approved` row per host:port is trusted:
    mode ``pin`` trusts exactly that certificate (SHA-256 of the DER), mode
    ``ca`` means the host presented a publicly trusted certificate on first
    use, so it must keep doing so. Anything else is stored as `pending`."""
    __tablename__ = "tls_certificates"

    id = Column(Integer, primary_key=True, index=True)
    host = Column(String(255), nullable=False)
    port = Column(Integer, nullable=False)
    mode = Column(String(8), nullable=False, default="pin")  # pin | ca
    fingerprint = Column(String(64), nullable=False)  # sha256 hex of the leaf DER
    pem = Column(Text, nullable=False)
    subject = Column(String(512), nullable=True)
    issuer = Column(String(512), nullable=True)
    dns_names = Column(Text, nullable=True)  # comma-separated SAN DNS names
    not_after = Column(DateTime, nullable=True)
    status = Column(String(16), nullable=False, default="pending")  # approved | pending
    first_seen = Column(DateTime, default=utcnow, nullable=False)
    last_seen = Column(DateTime, default=utcnow, nullable=False)
    approved_at = Column(DateTime, nullable=True)
    approved_by = Column(Integer, ForeignKey("users.id"), nullable=True)  # NULL + approved = automatic

    __table_args__ = (
        UniqueConstraint("host", "port", "fingerprint", name="uq_tls_certificate"),
        Index("ix_tls_certificates_host_port", "host", "port"),
    )


class VmScanResult(Base):
    """Scan results reported by VM agents"""
    __tablename__ = "vm_scan_results"

    id = Column(Integer, primary_key=True, index=True)
    vm_agent_id = Column(Integer, ForeignKey("vm_agents.id"), nullable=False)
    scan_type = Column(Enum(ScanType), nullable=False)
    status = Column(Enum(ScanStatus), default=ScanStatus.PENDING, nullable=False)
    result_json = Column(Text, nullable=True)
    summary = Column(Text, nullable=True)
    severity = Column(Enum(ScanSeverity), default=ScanSeverity.INFO, nullable=False)
    scanned_at = Column(DateTime, default=utcnow, nullable=False)

    # Relationships
    agent = relationship("VmAgent", back_populates="scan_results")


class VmScanCache(Base):
    """Cached results of automated or manual update/security checks"""
    __tablename__ = "vm_scan_cache"

    id = Column(Integer, primary_key=True, index=True)
    vm_id = Column(Integer, ForeignKey("virtual_machines.id"), nullable=False)
    scan_type = Column(String(20), nullable=False)   # "updates" or "security"
    result_json = Column(Text, nullable=True)
    scanned_at = Column(DateTime, nullable=True)
    severity = Column(String(20), nullable=True)     # ok / warning / critical
    summary = Column(String(500), nullable=True)

    __table_args__ = (UniqueConstraint("vm_id", "scan_type", name="uq_vm_scan_cache"),)

    vm = relationship("VirtualMachine")


class StandaloneBMC(Base):
    """Standalone iDRAC/iLO entry not tied to a Proxmox host or PBS server"""
    __tablename__ = "standalone_bmc"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(100), unique=True, nullable=False)
    description = Column(String(500), nullable=True)
    idrac_hostname = Column(String(255), nullable=False)
    idrac_port = Column(Integer, default=443, nullable=False)
    idrac_username = Column(String(100), nullable=False)
    idrac_password = Column(String(255), nullable=False)  # Encrypted
    idrac_type = Column(String(20), nullable=False, default="idrac")  # "idrac" or "ilo"
    idrac_use_ssh = Column(Boolean, default=False, nullable=True)
    is_active = Column(Boolean, default=True, nullable=False)
    created_at = Column(DateTime, default=utcnow, nullable=False)
    updated_at = Column(DateTime, default=utcnow, onupdate=utcnow, nullable=False)


class PBSServer(Base):
    """Proxmox Backup Server configuration"""
    __tablename__ = "pbs_servers"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(100), unique=True, nullable=False)
    hostname = Column(String(255), nullable=False)
    port = Column(Integer, default=8007, nullable=False)
    username = Column(String(100), nullable=False)  # e.g. "root@pam"
    password = Column(String(255), nullable=True)   # Encrypted
    api_token_id = Column(String(100), nullable=True)
    api_token_secret = Column(String(255), nullable=True)  # Encrypted
    verify_ssl = Column(Boolean, default=False, nullable=False)
    is_active = Column(Boolean, default=True, nullable=False)
    created_at = Column(DateTime, default=utcnow, nullable=False)
    updated_at = Column(DateTime, default=utcnow, onupdate=utcnow, nullable=False)

    # iDRAC / iLO out-of-band management
    idrac_hostname = Column(String(255), nullable=True)
    idrac_port = Column(Integer, default=443, nullable=True)
    idrac_username = Column(String(100), nullable=True)
    idrac_password = Column(String(255), nullable=True)  # Encrypted
    idrac_type = Column(String(20), nullable=True)  # "idrac", "ilo", or None
    idrac_use_ssh = Column(Boolean, default=False, nullable=True)


class ApiKey(Base):
    """API keys for programmatic access"""
    __tablename__ = "api_keys"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    name = Column(String(100), nullable=False)
    key_hash = Column(String(255), nullable=False, unique=True)  # bcrypt hash of the key
    key_prefix = Column(String(8), nullable=False)  # first 8 chars for display
    last_used = Column(DateTime, nullable=True)
    expires_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=utcnow, nullable=False)
    is_active = Column(Boolean, default=True, nullable=False)
    user = relationship("User", backref="api_keys")


class LLMDeployment(Base):
    """LLM deployment record - tracks VMs deployed as LLM inference servers"""
    __tablename__ = "llm_deployments"

    id = Column(Integer, primary_key=True, index=True)
    vm_id = Column(Integer, ForeignKey("virtual_machines.id"), nullable=False)
    engine = Column(String(50), nullable=False)       # ollama, llama.cpp
    model = Column(String(100), nullable=False)       # llama3.1:8b, mistral:7b, etc.
    ui_type = Column(String(50), nullable=False)      # open-webui, api-only
    gpu_enabled = Column(Boolean, default=False, nullable=False)
    gpu_type = Column(String(50), nullable=True)      # nvidia, amd
    gpu_device_id = Column(String(100), nullable=True)  # PCI device ID for passthrough
    os_variant = Column(String(50), nullable=False)   # ubuntu2404, ubuntu2204
    created_by = Column(Integer, ForeignKey("users.id"), nullable=False)
    created_at = Column(DateTime, default=utcnow, nullable=False)

    # Relationships
    vm = relationship("VirtualMachine")


class Notification(Base):
    """In-app notification for a user"""
    __tablename__ = "notifications"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    title = Column(String(255), nullable=False)
    message = Column(Text, nullable=False)
    type = Column(String(20), default="info", nullable=False)  # info/success/warning/error
    read = Column(Boolean, default=False, nullable=False)
    action_url = Column(String(500), nullable=True)
    created_at = Column(DateTime, default=utcnow, nullable=False)

    # Relationships
    user = relationship("User", backref="notifications")


class WebhookDelivery(Base):
    """Delivery log for webhook calls"""
    __tablename__ = "webhook_deliveries"

    id = Column(Integer, primary_key=True, index=True)
    webhook_id = Column(String(36), nullable=False, index=True)  # UUID string from SystemSettings JSON
    event = Column(String(100), nullable=False)
    status_code = Column(Integer, nullable=True)
    success = Column(Boolean, default=False, nullable=False)
    response_body = Column(Text, nullable=True)
    created_at = Column(DateTime, default=utcnow, nullable=False)


class TotpBackupCode(Base):
    """Backup codes for TOTP 2FA recovery"""
    __tablename__ = "totp_backup_codes"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    code_hash = Column(String(255), nullable=False)
    used = Column(Boolean, default=False, nullable=False)
    used_at = Column(DateTime, nullable=True)

    user = relationship("User", backref="totp_backup_codes")


class RefreshToken(Base):
    """Refresh token store for rotation and revocation"""
    __tablename__ = "refresh_tokens"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    token_hash = Column(String(255), unique=True, nullable=False, index=True)
    ip_address = Column(String(50), nullable=True)
    user_agent = Column(String(500), nullable=True)
    # Stays the same when the token is renewed; access tokens name it in their "sid" claim
    session_id = Column(String(43), nullable=True, index=True)
    created_at = Column(DateTime, default=utcnow, nullable=False)
    expires_at = Column(DateTime, nullable=False)
    revoked = Column(Boolean, default=False, nullable=False)
    revoked_at = Column(DateTime, nullable=True)

    user = relationship("User", backref="refresh_tokens")


class VMGroup(Base):
    """Logical VM grouping (beyond Proxmox tags) — stored locally in Depl0y DB"""
    __tablename__ = "vm_groups"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(100), unique=True, nullable=False)
    description = Column(String(500), nullable=True)
    color = Column(String(7), default="#3b82f6", nullable=False)  # hex color
    host_id = Column(Integer, ForeignKey("proxmox_hosts.id"), nullable=True)
    vmids = Column(Text, default="[]", nullable=False)  # JSON array of vmid strings
    created_at = Column(DateTime, default=utcnow, nullable=False)

    host = relationship("ProxmoxHost", backref="vm_groups")


class UserHostPermission(Base):
    """Depl0y-level permission: which local users can access which Proxmox hosts."""
    __tablename__ = "user_host_permissions"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    host_id = Column(Integer, ForeignKey("proxmox_hosts.id"), nullable=False)
    can_view = Column(Boolean, default=True, nullable=False)
    can_manage = Column(Boolean, default=False, nullable=False)
    can_admin = Column(Boolean, default=False, nullable=False)
    created_at = Column(DateTime, default=utcnow, nullable=False)

    __table_args__ = (UniqueConstraint("user_id", "host_id", name="uq_user_host_perm"),)

    user = relationship("User", backref="host_permissions")
    host = relationship("ProxmoxHost", backref="user_permissions")


# ─────────────────────────────────────────────────────────────────────────────
# AI Reports subsystem
# ─────────────────────────────────────────────────────────────────────────────

class AIProviderSettings(Base):
    """Global AI provider configuration (one row per provider)."""
    __tablename__ = "ai_provider_settings"

    id = Column(Integer, primary_key=True, index=True)
    provider = Column(String(50), unique=True, nullable=False)  # e.g. "openai"
    api_key = Column(Text, nullable=True)       # Fernet-encrypted
    model = Column(String(100), nullable=False, default="gpt-4o-mini")
    enabled = Column(Boolean, default=True, nullable=False)
    last_test_at = Column(DateTime, nullable=True)
    last_test_ok = Column(Boolean, nullable=True)
    created_by_user_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime, default=utcnow, nullable=False)
    updated_at = Column(DateTime, default=utcnow, onupdate=utcnow, nullable=False)


class PowerCostSettings(Base):
    """Singleton electricity/cost settings (id=1)."""
    __tablename__ = "power_cost_settings"

    id = Column(Integer, primary_key=True, index=True)
    electricity_rate_per_kwh = Column(Float, default=0.12, nullable=False)
    currency = Column(String(10), default="USD", nullable=False)
    updated_at = Column(DateTime, default=utcnow, onupdate=utcnow, nullable=False)


class NodePowerProfile(Base):
    """Idle/load watt profile per node. node_id=NULL is the cluster-wide default."""
    __tablename__ = "node_power_profiles"

    id = Column(Integer, primary_key=True, index=True)
    node_id = Column(Integer, ForeignKey("proxmox_nodes.id"), nullable=True)
    idle_watts = Column(Integer, nullable=False, default=120)
    load_watts = Column(Integer, nullable=False, default=350)
    updated_at = Column(DateTime, default=utcnow, onupdate=utcnow, nullable=False)

    __table_args__ = (UniqueConstraint("node_id", name="uq_node_power_profile"),)

    node = relationship("ProxmoxNode")


class ReportRun(Base):
    """A single AI-reports generation run (historical record)."""
    __tablename__ = "ai_report_runs"

    id = Column(Integer, primary_key=True, index=True)
    title = Column(String(255), nullable=False)
    report_type = Column(String(40), nullable=False, index=True)   # health/optimization/redundancy/power/hardware/capacity/comprehensive
    scope_type = Column(String(20), nullable=False, default="global")  # global/cluster/node
    scope_ref = Column(String(255), nullable=True)                     # host id / node name

    status = Column(String(30), nullable=False, default="queued")     # queued/running/complete/complete_ai_failed/failed
    created_by_user_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime, default=utcnow, nullable=False, index=True)
    completed_at = Column(DateTime, nullable=True)

    model_used = Column(String(100), nullable=True)
    token_usage_json = Column(Text, nullable=True)
    findings_json = Column(Text, nullable=True)        # deterministic rules output
    ai_narrative_json = Column(Text, nullable=True)    # LLM response JSON
    rendered_markdown = Column(Text, nullable=True)
    rendered_html = Column(Text, nullable=True)
    assumptions_json = Column(Text, nullable=True)
    data_freshness_seconds = Column(Integer, nullable=True)
    error_message = Column(Text, nullable=True)
    manual_notes = Column(Text, nullable=True)


class ReportSchedule(Base):
    """Recurring report schedule."""
    __tablename__ = "ai_report_schedules"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(200), nullable=False)
    report_type = Column(String(40), nullable=False)
    scope_type = Column(String(20), nullable=False, default="global")
    scope_ref = Column(String(255), nullable=True)
    cadence = Column(String(20), nullable=False, default="weekly")  # daily/weekly/monthly/cron
    cron_expr = Column(String(100), nullable=True)
    enabled = Column(Boolean, default=True, nullable=False)
    last_run_at = Column(DateTime, nullable=True)
    next_run_at = Column(DateTime, nullable=True, index=True)
    include_executive_summary = Column(Boolean, default=True, nullable=False)
    include_raw_appendix = Column(Boolean, default=True, nullable=False)
    # Delivery of finished runs (in-app notification is always sent)
    deliver_email = Column(Boolean, default=False, nullable=False)
    deliver_webhook = Column(Boolean, default=False, nullable=False)
    deliver_slack = Column(Boolean, default=False, nullable=False)
    email_to = Column(String(500), nullable=True)  # comma-separated; empty = smtp_to setting
    created_by_user_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime, default=utcnow, nullable=False)
    updated_at = Column(DateTime, default=utcnow, onupdate=utcnow, nullable=False)


class BmcReading(Base):
    """One BMC poll result (iDRAC/iLO), kept 120 days for the history charts."""
    __tablename__ = "bmc_readings"

    id = Column(Integer, primary_key=True, index=True)
    bmc_key = Column(String(64), nullable=False)  # e.g. "pve_node:3", same as the status cache
    captured_at = Column(DateTime, default=utcnow, nullable=False)
    reachable = Column(Boolean, nullable=False, default=True)
    power_state = Column(String(32), nullable=True)
    health = Column(String(32), nullable=True)
    consumed_watts = Column(Float, nullable=True)
    max_temp_c = Column(Float, nullable=True)

    __table_args__ = (
        Index("ix_bmc_readings_key_captured", "bmc_key", "captured_at"),
    )


class NodeMetricSnapshot(Base):
    """Periodic point-in-time metric snapshot per node (rolling history)."""
    __tablename__ = "node_metric_snapshots"

    id = Column(Integer, primary_key=True, index=True)
    node_id = Column(Integer, ForeignKey("proxmox_nodes.id"), nullable=False)
    captured_at = Column(DateTime, default=utcnow, nullable=False)
    cpu_pct = Column(Float, nullable=True)
    memory_pct = Column(Float, nullable=True)
    disk_pct = Column(Float, nullable=True)
    vm_count = Column(Integer, nullable=True)
    lxc_count = Column(Integer, nullable=True)

    __table_args__ = (
        Index("ix_node_metric_snapshots_node_captured", "node_id", "captured_at"),
    )

    node = relationship("ProxmoxNode")
