#!/bin/bash

# Depl0y Setup Script
# This script sets up Depl0y on a fresh server

set -e

echo "========================================="
echo "  Depl0y Installation Script"
echo "========================================="
echo ""

# Check if running as root
if [ "$EUID" -ne 0 ]; then
    echo "Please run as root (use sudo)"
    exit 1
fi

# Detect OS
if [ -f /etc/os-release ]; then
    . /etc/os-release
    OS=$ID
    VERSION=$VERSION_ID
else
    echo "Cannot detect OS. Exiting."
    exit 1
fi

echo "Detected OS: $OS $VERSION"
echo ""

# Check local container tools
# This script runs as root. Do not bootstrap the runtime from a network script
# or a mutable release URL.
if ! command -v docker >/dev/null 2>&1; then
    echo "Install Docker from a trusted package source before running setup." >&2
    exit 1
fi
if docker compose version >/dev/null 2>&1; then
    compose=(docker compose)
elif command -v docker-compose >/dev/null 2>&1 && docker-compose version >/dev/null 2>&1; then
    compose=(docker-compose)
else
    echo "Install Docker Compose from a trusted package source before running setup." >&2
    exit 1
fi

# Generate secrets
echo "Generating secure secrets..."

# .env holds the database passwords and the keys: readable by its owner only
if [ ! -f .env ]; then
    install -m 0600 .env.example .env

    # Generate SECRET_KEY (64 character random string)
    SECRET_KEY=$(openssl rand -hex 32)
    sed -i "s|SECRET_KEY=.*|SECRET_KEY=$SECRET_KEY|" .env

    # Generate ENCRYPTION_KEY (Fernet key)
    ENCRYPTION_KEY=$(python3 -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())" 2>/dev/null || openssl rand -base64 32)
    sed -i "s|ENCRYPTION_KEY=.*|ENCRYPTION_KEY=$ENCRYPTION_KEY|" .env

    # Generate database passwords
    MYSQL_ROOT_PASSWORD=$(openssl rand -hex 16)
    MYSQL_PASSWORD=$(openssl rand -hex 16)
    sed -i "s|MYSQL_ROOT_PASSWORD=.*|MYSQL_ROOT_PASSWORD=$MYSQL_ROOT_PASSWORD|" .env
    sed -i "s|MYSQL_PASSWORD=.*|MYSQL_PASSWORD=$MYSQL_PASSWORD|" .env

    echo ".env file created with secure random secrets"
else
    chmod 0600 .env
    echo ".env file already exists, skipping secret generation"
fi

echo ""

# Create necessary directories
echo "Creating directories..."
mkdir -p /var/lib/depl0y/{isos,cloud-init,ssh_keys}
mkdir -p /var/log/depl0y
chmod 750 /var/lib/depl0y
chmod 750 /var/log/depl0y

echo ""

# Build and start containers
echo "Building and starting Docker containers..."
"${compose[@]}" up -d --build

echo ""
echo "Waiting for services to start..."
sleep 10

# Run database migrations
echo "Running database migrations..."
"${compose[@]}" exec -T backend alembic upgrade head || echo "Note: Alembic migrations may need to be configured"

# Create default admin user
unset ADMIN_USER ADMIN_EMAIL ADMIN_PASSWORD
echo ""
echo "Creating default admin user..."
IFS= read -rp "Enter admin username (default: admin): " ADMIN_USER
ADMIN_USER=${ADMIN_USER:-admin}

IFS= read -rp "Enter admin email: " ADMIN_EMAIL
while [ -z "$ADMIN_EMAIL" ]; do
    echo "Email cannot be empty"
    IFS= read -rp "Enter admin email: " ADMIN_EMAIL
done

IFS= read -rsp "Enter admin password: " ADMIN_PASSWORD
echo ""
while [ ${#ADMIN_PASSWORD} -lt 8 ]; do
    echo "Password must be at least 8 characters"
    IFS= read -rsp "Enter admin password: " ADMIN_PASSWORD
    echo ""
done

# Create admin user via Python script
# Keep credentials out of Python source, environment variables and argv.
admin_script=$(cat <<'PYTHON'
import sys
from app.core.database import SessionLocal
from app.models import User, UserRole
from app.core.security import get_password_hash

username, email, password = sys.stdin.buffer.read().decode('utf-8').split('\0')
db = SessionLocal()
try:
    # Check if user exists
    existing_user = db.query(User).filter(User.username == username).first()
    if existing_user:
        print("User already exists")
    else:
        # Create admin user
        admin = User(
            username=username,
            email=email,
            hashed_password=get_password_hash(password),
            role=UserRole.ADMIN,
            is_active=True
        )
        db.add(admin)
        db.commit()
        print("Admin user created successfully")
except Exception:
    db.rollback()
    sys.exit("Error creating admin user")
finally:
    db.close()
PYTHON
)
printf '%s\0%s\0%s' "$ADMIN_USER" "$ADMIN_EMAIL" "$ADMIN_PASSWORD" |
    "${compose[@]}" exec -T backend python3 -c "$admin_script"
unset ADMIN_PASSWORD

echo ""
echo "========================================="
echo "  Installation Complete!"
echo "========================================="
echo ""
echo "Depl0y is now running!"
echo ""
echo "Access the web interface at: http://$(hostname -I | awk '{print $1}')"
echo ""
echo "Default credentials:"
echo "  Username: $ADMIN_USER"
echo "  Password: (the one you just entered)"
echo ""
echo "Important: Change the default admin password after first login!"
echo ""
echo "To view logs:"
echo "  ${compose[*]} logs -f"
echo ""
echo "To stop Depl0y:"
echo "  ${compose[*]} down"
echo ""
echo "To start Depl0y:"
echo "  ${compose[*]} up -d"
echo ""
echo "========================================="
