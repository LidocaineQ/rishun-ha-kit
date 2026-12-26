#!/usr/bin/env bash
# 路线 B · 通用 Linux 服务器（Ubuntu / Debian / Linux Mint）幂等部署与卸载脚本
# 用法：
#   安装/升级：bash deploy/linux/install.sh
#   彻底卸载：bash deploy/linux/install.sh --uninstall
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/../.." && pwd)"
TARGET_DIR="${TARGET_DIR:-/opt/homelab/rishun-bridge}"
SERVICE_NAME="rishun-ha-bridge.service"
SERVICE_USER="${SERVICE_USER:-rishun-bridge}"
SERVICE_GROUP="${SERVICE_GROUP:-${SERVICE_USER}}"
SYSTEMD_UNIT_DST="/etc/systemd/system/${SERVICE_NAME}"

if [[ "${EUID}" -ne 0 ]]; then
    SUDO="sudo"
else
    SUDO=""
fi

if [[ "${1:-}" == "--uninstall" ]]; then
    echo "[卸载] 停止并移除 ${SERVICE_NAME}..."
    ${SUDO} systemctl stop "${SERVICE_NAME}" 2>/dev/null || true
    ${SUDO} systemctl disable "${SERVICE_NAME}" 2>/dev/null || true
    ${SUDO} rm -f "${SYSTEMD_UNIT_DST}"
    ${SUDO} systemctl daemon-reload
    echo "[卸载] systemd 服务已移除。配置目录 ${TARGET_DIR} 与低权限账户 ${SERVICE_USER} 已保留，如需彻底删除请手动执行："
    echo "  sudo rm -rf ${TARGET_DIR} && sudo userdel ${SERVICE_USER} 2>/dev/null || true"
    exit 0
fi

echo "[1/6] 检查 Python 3 并运行离线自检测试..."
python3 --version
PYTHONPATH="${REPO_ROOT}" python3 -m unittest discover -s "${REPO_ROOT}/tests" -p "test_*.py"

echo "[2/6] 创建或复核专用低权限运行账户 (${SERVICE_USER})..."
if ! id -u "${SERVICE_USER}" >/dev/null 2>&1; then
    NOLOGIN_BIN="$(command -v nologin || echo /usr/sbin/nologin)"
    ${SUDO} useradd --system --no-create-home --shell "${NOLOGIN_BIN}" --user-group "${SERVICE_USER}"
fi

echo "[3/6] 同步 rishun_bridge 与 tools 到 ${TARGET_DIR}..."
${SUDO} mkdir -p "${TARGET_DIR}/rishun_bridge" "${TARGET_DIR}/tools" "${TARGET_DIR}/tests"
${SUDO} cp -f "${REPO_ROOT}"/rishun_bridge/*.py "${TARGET_DIR}/rishun_bridge/"
${SUDO} cp -f "${REPO_ROOT}"/tools/*.py "${TARGET_DIR}/tools/"
${SUDO} cp -f "${REPO_ROOT}"/tests/*.py "${TARGET_DIR}/tests/"

ENV_FILE="${TARGET_DIR}/.env"
if ! ${SUDO} test -f "${ENV_FILE}"; then
    echo "[4/6] 初始化 ${ENV_FILE}（权限 600，属主 ${SERVICE_USER}，请随后填写 GATEWAY_HOST 与 MQTT 凭据）..."
    ${SUDO} cp "${SCRIPT_DIR}/.env.example" "${ENV_FILE}"
else
    echo "[4/6] 保留现有 ${ENV_FILE}（幂等升级不覆盖已有凭据）。"
fi
${SUDO} chown -R "${SERVICE_USER}:${SERVICE_GROUP}" "${TARGET_DIR}"
${SUDO} chmod 750 "${TARGET_DIR}"
${SUDO} chmod 600 "${ENV_FILE}"

echo "[5/6] 渲染并启用 ${SYSTEMD_UNIT_DST}（非 root 低权限运行）..."
PYTHON_BIN="$(command -v python3)"
TMP_UNIT="$(mktemp)"
sed \
    -e "s|__TARGET_DIR__|${TARGET_DIR}|g" \
    -e "s|__PYTHON_BIN__|${PYTHON_BIN}|g" \
    -e "s|__SERVICE_USER__|${SERVICE_USER}|g" \
    -e "s|__SERVICE_GROUP__|${SERVICE_GROUP}|g" \
    "${SCRIPT_DIR}/rishun-ha-bridge.service.template" > "${TMP_UNIT}"
${SUDO} cp -f "${TMP_UNIT}" "${SYSTEMD_UNIT_DST}"
rm -f "${TMP_UNIT}"

${SUDO} systemctl daemon-reload
${SUDO} systemctl enable "${SERVICE_NAME}"
${SUDO} systemctl restart "${SERVICE_NAME}"

echo "[6/6] 服务状态："
${SUDO} systemctl --no-pager --full status "${SERVICE_NAME}" || true
echo ""
echo "部署完成！常用排障命令："
echo "  查看实时日志：journalctl -u ${SERVICE_NAME} -f"
echo "  运行分层验证：PYTHONPATH=${TARGET_DIR} python3 -m rishun_bridge verify --gateway-host <你的网关IP> --json"
