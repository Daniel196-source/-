# -*- coding: utf-8 -*-
"""股票多维速览 - 本地 Web 服务（源码 / 单文件 exe 双模式）。"""
import logging
import os
import socket
import sys
import threading
import time
import webbrowser

from flask import Flask, jsonify, render_template, request

from data_sources import fetch_all

FROZEN = getattr(sys, "frozen", False)
RES_BASE = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
USER_DATA = (os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"), "StockInsight")
             if FROZEN else os.path.dirname(os.path.abspath(__file__)))
os.makedirs(USER_DATA, exist_ok=True)

logging.basicConfig(
    filename=os.path.join(USER_DATA, "runtime.log"),
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
    encoding="utf-8",
)
log = logging.getLogger("stock-insight")

app = Flask(
    __name__,
    template_folder=os.path.join(RES_BASE, "templates"),
    static_folder=os.path.join(RES_BASE, "static"),
)
app.config["JSON_AS_ASCII"] = False


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/api/stock")
def api_stock():
    code = (request.args.get("code") or "").strip()
    if not code:
        return jsonify({"ok": False, "error": "请输入股票代码"}), 400
    try:
        return jsonify(fetch_all(code))
    except Exception as exc:  # noqa: BLE001
        log.exception("查询失败: %s", code)
        return jsonify({"ok": False, "error": f"服务内部错误：{exc}"}), 500


@app.route("/api/health")
def health():
    return jsonify({"ok": True})


def pick_port(start=8765, tries=40):
    for port in range(start, start + tries):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            try:
                sock.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    return start


def open_browser_later(url):
    time.sleep(1.5)
    try:
        webbrowser.open(url)
        log.info("已打开浏览器: %s", url)
    except Exception:  # noqa: BLE001
        log.exception("自动打开浏览器失败，请手动访问 %s", url)


def main():
    port = pick_port()
    url = f"http://127.0.0.1:{port}"
    log.info("服务启动: %s (onefile=%s)", url, FROZEN)
    threading.Thread(target=open_browser_later, args=(url,), daemon=True).start()
    try:
        print("股票多维速览已启动，请在浏览器打开：" + url)
    except Exception:  # noqa: BLE001 - noconsole 模式下可能没有 stdout
        pass
    app.run(host="127.0.0.1", port=port, threaded=True, debug=False, use_reloader=False)


if __name__ == "__main__":
    try:
        main()
    except Exception:  # noqa: BLE001
        log.exception("程序启动失败")
        raise
