#!/bin/bash
set -e
HOME_DIR="/home/${SSH_USER}"

# Host keys: guardadas no volume, mas usadas a partir de uma cópia interna
# (os volumes do Synology forçam permissões 0755 que o sshd rejeita)
mkdir -p /etc/ssh/keys
[ -f /etc/ssh/keys/ssh_host_ed25519_key ] || ssh-keygen -q -t ed25519 -N "" -f /etc/ssh/keys/ssh_host_ed25519_key
install -m 600 -o root -g root /etc/ssh/keys/ssh_host_ed25519_key     /etc/ssh/ssh_host_ed25519_key
install -m 644 -o root -g root /etc/ssh/keys/ssh_host_ed25519_key.pub /etc/ssh/ssh_host_ed25519_key.pub
grep -q "^HostKey /etc/ssh/ssh_host_ed25519_key" /etc/ssh/sshd_config || \
    echo "HostKey /etc/ssh/ssh_host_ed25519_key" >> /etc/ssh/sshd_config

# Utilizadores SSH (principal + extra opcional) e chaves públicas (ficheiro e/ou variáveis)
/usr/local/sbin/ssh-utilizadores.sh

# Pasta da chave Tesla editável pelo utilizador SSH
mkdir -p /var/www/html/.well-known/appspecific
chown -R "${SSH_USER}:${SSH_USER}" /var/www/html 2>/dev/null || true

# Pasta da configuração/chaves/tokens Tesla (volume ./tesla)
mkdir -p /opt/tesla
chown -R "${SSH_USER}:${SSH_USER}" /opt/tesla 2>/dev/null || true

/usr/sbin/sshd -t && /usr/sbin/sshd || echo "ERRO: configuração do sshd inválida; SSH indisponível"

# Gateway: API interna (8000, só rede Docker) e portal admin (8001, LAN), como o utilizador SSH
cd /opt/gateway
runuser -u "${SSH_USER}" -- python3 -c "import sys; sys.path.insert(0,'/opt/gateway'); import common; common.init_db(); common.limpar_logs()" \
    || echo "AVISO: não foi possível inicializar /opt/tesla/gateway.db"
# (reiniciam sozinhos se o gunicorn terminar, ex. "Worker failed to boot" com a base de dados bloqueada)
runuser -u "${SSH_USER}" -- bash -c 'while true; do gunicorn --chdir /opt/gateway --bind 0.0.0.0:8000 --workers 1 --threads 4 \
    --access-logfile - --error-logfile - gateway:app; echo "gateway (8000) terminou; a reiniciar em 5 s"; sleep 5; done' &
runuser -u "${SSH_USER}" -- bash -c 'while true; do gunicorn --chdir /opt/gateway --bind 0.0.0.0:8001 --workers 1 --threads 2 \
    --error-logfile - admin:app; echo "admin (8001) terminou; a reiniciar em 5 s"; sleep 5; done' &
# Recolha de viagens e backup diário (reinicia sozinha se terminar)
runuser -u "${SSH_USER}" -- bash -c 'cd /opt/gateway; while true; do python3 recolha.py; sleep 10; done' &

exec nginx -g 'daemon off;'
