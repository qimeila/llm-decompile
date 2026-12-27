#!/usr/bin/env bash
# Debian 13 (trixie) 环境初始化脚本 —— llm-decompile MVP
# 用法（root）：bash bootstrap-debian13.sh
# 可选环境变量：
#   HEIMDALL_LOCAL_FILE=/path/to/heimdall-linux-amd64   # 本地已下载好的二进制，跳过 GitHub 直连
#   SKIP_GIGAHORSE=1                                    # 跳过拉取 Gigahorse 镜像
set -euo pipefail

[ "$(id -u)" -eq 0 ] || { echo "请用 root 运行"; exit 1; }

echo "== [1/8] apt 源 -> 阿里云 =="
if [ -f /etc/apt/sources.list.d/debian.sources ]; then
  # Debian 13 默认用 deb822 + /etc/apt/mirrors/*.list
  [ -f /etc/apt/mirrors/debian.list ] && echo "https://mirrors.aliyun.com/debian" > /etc/apt/mirrors/debian.list
  [ -f /etc/apt/mirrors/debian-security.list ] && echo "https://mirrors.aliyun.com/debian-security" > /etc/apt/mirrors/debian-security.list
  [ -s /etc/apt/sources.list ] && mv -f /etc/apt/sources.list /etc/apt/sources.list.bak
else
  for f in /etc/apt/sources.list /etc/apt/sources.list.d/*.sources; do
    [ -f "$f" ] || continue
    sed -i -E 's#https?://(deb\.debian\.org|ftp\.(us\.)?debian\.org|security\.debian\.org|mirrors\.tuna\.tsinghua\.edu\.cn|mirrors\.ustc\.edu\.cn)#http://mirrors.aliyun.com#g' "$f"
  done
fi
apt-get update -y

echo "== [2/8] 基础包 =="
export DEBIAN_FRONTEND=noninteractive
apt-get install -y git curl ca-certificates unzip jq build-essential pkg-config libssl-dev python3-pip

echo "== [3/8] 4G swap =="
if [ ! -f /swapfile ]; then
  fallocate -l 4G /swapfile || dd if=/dev/zero of=/swapfile bs=1M count=4096 status=none
  chmod 600 /swapfile
  mkswap /swapfile >/dev/null
fi
swapon /swapfile 2>/dev/null || true
grep -q '^/swapfile ' /etc/fstab || echo '/swapfile none swap sw 0 0' >> /etc/fstab
echo 'vm.swappiness=20' > /etc/sysctl.d/99-swap.conf
sysctl -p /etc/sysctl.d/99-swap.conf >/dev/null

echo "== [4/8] Docker（阿里云 docker-ce 镜像源）=="
install -m 0755 -d /etc/apt/keyrings
curl -fsSL https://mirrors.aliyun.com/docker-ce/linux/debian/gpg -o /etc/apt/keyrings/docker.asc
chmod a+r /etc/apt/keyrings/docker.asc
echo "deb [arch=amd64 signed-by=/etc/apt/keyrings/docker.asc] https://mirrors.aliyun.com/docker-ce/linux/debian trixie stable" \
  > /etc/apt/sources.list.d/docker.list
apt-get update -y
apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
systemctl enable --now docker

echo "== [5/8] solc-select（venv + 阿里云 PyPI）=="
apt-get install -y python3-venv
python3 -m venv /opt/solc-select-venv
/opt/solc-select-venv/bin/pip install -q -i https://mirrors.aliyun.com/pypi/simple/ solc-select
ln -sf /opt/solc-select-venv/bin/solc-select /usr/local/bin/solc-select
ln -sf /opt/solc-select-venv/bin/solc /usr/local/bin/solc
solc-select install 0.4.26 0.5.17 0.6.12 0.7.6 0.8.20 0.8.24 0.8.28 0.8.30
solc-select use 0.8.24

echo "== [6/8] Heimdall（预编译二进制，需 glibc>=2.39；trixie 为 2.41）=="
if [ -n "${HEIMDALL_LOCAL_FILE:-}" ] && [ -f "$HEIMDALL_LOCAL_FILE" ]; then
  install -m 0755 "$HEIMDALL_LOCAL_FILE" /usr/local/bin/heimdall
else
  curl -fL --retry 5 --retry-delay 3 --max-time 900 \
    -o /usr/local/bin/heimdall \
    https://github.com/Jon-Becker/heimdall-rs/releases/download/0.9.3/heimdall-linux-amd64
  chmod +x /usr/local/bin/heimdall
fi
/usr/local/bin/heimdall --version

echo "== [7/8] Gigahorse 镜像 =="
if [ "${SKIP_GIGAHORSE:-0}" != "1" ]; then
  docker pull ghcr.io/nevillegrech/gigahorse-toolchain:latest
  docker run --rm ghcr.io/nevillegrech/gigahorse-toolchain:latest > /tmp/gh_help.txt 2>&1 || true
  head -5 /tmp/gh_help.txt
fi

echo "== [8/8] 验证 =="
docker --version
docker compose version
solc --version
heimdall --version
free -h
df -h /
echo "DONE"
