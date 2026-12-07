#!/bin/zsh
# Claude 程序管理 啟動腳本（支援 PORT 環境變數，預設 5098）
export LC_ALL=en_US.UTF-8 LANG=en_US.UTF-8

PORT="${PORT:-5098}"
if ! [[ "$PORT" =~ ^[0-9]+$ ]] || (( PORT < 1 || PORT > 65535 )); then
  echo "錯誤：PORT 必須為 1 到 65535 之間的整數（目前為：$PORT）" >&2
  exit 1
fi

cd "$(dirname "$0")" || exit 1
DIR="$(pwd -P)"
URL="http://127.0.0.1:${PORT}/"
mkdir -p logs

PIDS="$(/usr/sbin/lsof -nP -iTCP:"$PORT" -sTCP:LISTEN -t 2>/dev/null)"
if [ -n "$PIDS" ]; then
  for P in ${(f)PIDS}; do
    CWD="$(/usr/sbin/lsof -a -p "$P" -d cwd -Fn 2>/dev/null | sed -n 's/^n//p' | head -n 1)"
    if [ "$CWD" != "$DIR" ]; then
      echo "錯誤：port $PORT 已被其他程序（PID $P，cwd=$CWD）占用，不會結束它。請先確認該程序或改用其他 PORT。" >&2
      exit 1
    fi
  done
  echo "Claude 程序管理已在執行，直接開啟 $URL"
  /usr/bin/open "$URL"
  exit 0
fi

nohup /usr/bin/python3 app.py --port "$PORT" >> logs/server.log 2>&1 &
for i in {1..20}; do
  if /usr/bin/curl -fsS "${URL}api/health" >/dev/null 2>&1; then
    echo "已啟動：$URL"
    /usr/bin/open "$URL"
    exit 0
  fi
  sleep 0.5
done
echo "錯誤：10 秒內伺服器未就緒，請查看 $DIR/logs/server.log" >&2
exit 1
