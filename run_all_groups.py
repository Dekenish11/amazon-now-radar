import os
import json
import subprocess
import sys
import requests
from dotenv import load_dotenv

load_dotenv()

TOKEN = (os.environ.get("NOW_TELEGRAM_TOKEN") or os.environ.get("TELEGRAM_TOKEN") or "").strip()
CHAT_ID = (os.environ.get("NOW_CHAT_ID") or os.environ.get("CHAT_ID") or "").strip()


def run_parallel_groups():
    procs = []
    for g in ("a", "b", "c"):
        env = os.environ.copy()
        env["SCAN_GROUP"] = g
        p = subprocess.Popen([sys.executable, "now_runner.py"], env=env)
        procs.append((g, p))

    for g, p in procs:
        p.wait()
        print(f"✅ انتهت عملية المجموعة [{g.upper()}] بكود خروج: {p.returncode}")


def send_combined_summary():
    # A round's numbers must belong to that round. A state file refreshed only in
    # its sent-keys keeps the PREVIOUS round's __LAST_STATS__, and printing that
    # reads exactly like a fresh, confident result. Only a block tagged with this
    # run id counts.
    run_id = (os.environ.get("GITHUB_RUN_ID") or "").strip()
    total_items = 0
    total_sent = 0
    max_disc = 0
    all_healthy = True
    areas = []
    found_any = False

    for g in ("a", "b", "c"):
        path = f"sent_now_{g}.json"
        if not os.path.exists(path):
            continue
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            st = data.get("__LAST_STATS__")
            if isinstance(st, dict) and str(st.get("run_id") or "") == run_id:
                found_any = True
                areas.append(str(st.get("area", "NOT_CHECKED")))
                total_items += int(st.get("items", 0) or 0)
                total_sent += int(st.get("sent", 0) or 0)
                d = int(st.get("max_disc", 0) or 0)
                if d > max_disc:
                    max_disc = d
                if not bool(st.get("session_healthy", True)):
                    all_healthy = False
        except Exception:
            pass

    if not found_any:
        # No message to him for this one: "your numbers were not written" is not
        # something he can act on. Logged and annotated instead.
        print("[numbers-not-written] Alexandria round produced no stats block "
              "carrying this run id; nothing numeric was sent to any chat.")
        print("::warning::[numbers-not-written] Alexandria round: no stats block for this run")

    # A dead session scans nothing, and the bot has already sent the owners the
    # renew-your-cookies alert. A "0 products, 0 offers" summary adds nothing on
    # top of that and reads as a broken round, so it is logged, not sent.
    dead_session = found_any and total_items == 0 and not all_healthy
    if dead_session:
        print("[dead-session] Alexandria round scanned 0 products with an unhealthy "
              "session; the summary was not sent to any chat.")
        print("::warning::[dead-session] Alexandria round: 0 products, session warning, summary suppressed")

    if TOKEN and CHAT_ID and found_any and not dead_session:
        status_text = "سليمة ✅" if all_healthy else "تحذير ⚠️"
        area_ok = bool(areas) and all(a == "ALEXANDRIA" for a in areas)
        area_line = "📍 المنطقة: الإسكندرية ✅\n" if area_ok else f"📍 المنطقة: ⚠️ مش إسكندرية ({', '.join(areas)})\n"
        text = (
            "🏁 انتهت جولة Amazon Now:\n"
            f"{area_line}"
            f"• المنتجات المفحوصة: {total_items}\n"
            f"• العروض المُرسلة: {total_sent}\n"
            f"• أعلى خصم: {max_disc}%\n"
            f"• حالة الجلسة: {status_text}"
        )
        for cid in [c.strip() for c in CHAT_ID.split(",") if c.strip()]:
            try:
                requests.post(
                    f"https://api.telegram.org/bot{TOKEN}/sendMessage",
                    json={"chat_id": cid, "text": text, "disable_web_page_preview": True},
                    timeout=15,
                )
            except Exception:
                pass


if __name__ == "__main__":
    run_parallel_groups()
    send_combined_summary()
