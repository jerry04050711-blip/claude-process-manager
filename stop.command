#!/bin/zsh
# Claude 程序管理 停止腳本：只結束指定埠（預設 5098）上、工作目錄為本專案的 LISTEN 程序
export LC_ALL=en_US.UTF-8 LANG=en_US.UTF-8

PORT="${PORT:-5098}"
if ! [[ "$PORT" =~ ^[0-9]+$ ]] || (( PORT < 1 || PORT > 65535 )); then
  echo "錯誤：PORT 必須為 1 到 65535 之間的整數（目前為：$PORT）" >&2
  exit 1
fi

cd "$(dirname "$0")" || exit 1
DIR="$(pwd -P)"

PIDS="$(/usr/sbin/lsof -nP -iTCP:"$PORT" -sTCP:LISTEN -t 2>/dev/null)"
if [ -z "$PIDS" ]; then
  echo "port $PORT 沒有執行中的伺服器。"
  exit 0
fi
RC=0
for P in ${(f)PIDS}; do
  CWD="$(/usr/sbin/lsof -a -p "$P" -d cwd -Fn 2>/dev/null | sed -n 's/^n//p' | head -n 1)"
  if [ "$CWD" = "$DIR" ]; then
    kill -TERM "$P" && echo "已停止 Claude 程序管理（PID $P，port $PORT）。"
  else
    echo "拒絕：PID $P 的工作目錄不是本專案（$CWD），不會結束它。" >&2
    RC=1
  fi
done
exit $RC
