import os
import re
import threading
from pathlib import Path
from urllib.parse import urljoin, urlparse, unquote

import flet as ft
import requests
from bs4 import BeautifulSoup

BASE = "https://m-2as.onefd.edu.dz"
TERMS = ("الفرض", "فرض", "devoir", "assignment")
EXCLUDE = ("تصحيح", "الحل", "corrig", "solution", "answer", "تمارين", "exercice")
UA = (
    "Mozilla/5.0 (Linux; Android 12) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Mobile Safari/537.36"
)


def safe_name(s):
    s = re.sub(r'[\\/:*?"<>|]+', "_", s or "")
    s = re.sub(r"\s+", " ", s).strip(" ._")
    return s[:90] or "ملف"


def get_base_dir():
    """مجلد الحفظ على أندرويد (خاص بالتطبيق لكن يمكن الوصول إليه)."""
    for env in ("FLET_APP_STORAGE_DATA", "ANDROID_PRIVATE", "HOME"):
        val = os.environ.get(env)
        if val:
            try:
                p = Path(val) / "ONEFD"
                p.mkdir(parents=True, exist_ok=True)
                return p
            except Exception:
                continue
    p = Path.cwd() / "ONEFD"
    p.mkdir(parents=True, exist_ok=True)
    return p


def login(username, password):
    s = requests.Session()
    s.headers["User-Agent"] = UA

    # جلب صفحة الدخول (جرّب /login/index.php أولاً ثم /)
    r = s.get(BASE + "/login/index.php", timeout=30)
    if r.status_code != 200 or "logintoken" not in r.text:
        r = s.get(BASE + "/", timeout=30)

    soup = BeautifulSoup(r.text, "html.parser")
    tok_el = soup.select_one('input[name="logintoken"]')
    token = tok_el.get("value", "") if tok_el else ""

    r = s.post(
        BASE + "/login/index.php",
        data={
            "username": username,
            "password": password,
            "logintoken": token,
            "anchor": "",
        },
        timeout=30,
        allow_redirects=True,
    )

    if "/login/" in r.url or "loginerrormessage" in r.text:
        raise RuntimeError("فشل تسجيل الدخول — تحقق من البيانات.")
    return s


def get_learner_name(session, fallback):
    """محاولة استخراج الاسم الكامل من صفحة البروفايل."""
    try:
        r = session.get(BASE + "/user/profile.php", timeout=20)
        soup = BeautifulSoup(r.text, "html.parser")
        for sel in ("#maincontent h2", ".page-header-headings h1", "h1"):
            el = soup.select_one(sel)
            if el and el.get_text(strip=True):
                return safe_name(el.get_text(strip=True))
    except Exception:
        pass
    return safe_name(fallback)


def list_courses(session):
    for path in ("/my/courses.php", "/course/index.php"):
        try:
            r = session.get(BASE + path, timeout=30)
            if "course/view.php" not in r.text:
                continue
            soup = BeautifulSoup(r.text, "html.parser")
            courses = {}
            for a in soup.select('a[href*="course/view.php"]'):
                href = urljoin(BASE, a["href"]).split("#")[0]
                name = a.get("title", "").strip() or a.get_text(" ", strip=True)
                if name in ("الدخول", "المزيد", "الرئيسية", ""):
                    continue
                courses[href] = safe_name(name)
            if courses:
                return courses
        except Exception:
            continue
    return {}


def is_assignment(label, href):
    v = (label + " " + href).lower()
    return any(t in v for t in TERMS) and not any(x in v for x in EXCLUDE)


def find_assignments(session, course_url):
    r = session.get(course_url, timeout=30)
    soup = BeautifulSoup(r.text, "html.parser")
    found = {}
    for a in soup.select("a[href]"):
        href = urljoin(course_url, a["href"])
        if urlparse(href).netloc != urlparse(BASE).netloc:
            continue
        label = a.get_text(" ", strip=True) or a.get("title", "")
        if is_assignment(label, href) and (
            "mod/resource/view.php" in href
            or "mod/assign/view.php" in href
            or "pluginfile.php" in href
            or ".pdf" in href.lower()
        ):
            found[href] = label or "الفرض"
    return found


def download_pdf(session, href, out_dir, label):
    r = session.get(href, timeout=45, allow_redirects=True)
    content = r.content
    ctype = r.headers.get("Content-Type", "").lower()
    final_url = r.url

    # إذا كان الرابط صفحة HTML، ابحث داخلها عن رابط PDF
    if not (content.startswith(b"%PDF") or "application/pdf" in ctype):
        soup = BeautifulSoup(content, "html.parser")
        for a in soup.select("a[href]"):
            cand = urljoin(final_url, a["href"])
            if "pluginfile.php" in cand or ".pdf" in cand.lower():
                r = session.get(cand, timeout=45, allow_redirects=True)
                content = r.content
                ctype = r.headers.get("Content-Type", "").lower()
                final_url = r.url
                break

    if not (content.startswith(b"%PDF") or "application/pdf" in ctype):
        return None

    # اسم الملف من Content-Disposition إن وُجد
    cd = r.headers.get("Content-Disposition", "")
    m = re.search(r'filename\*?=(?:UTF-8\'\')?"?([^";]+)"?', cd, re.I)
    if m:
        fname = safe_name(unquote(m.group(1)))
    else:
        fname = safe_name(unquote(urlparse(final_url).path.split("/")[-1]))
    if not fname.lower().endswith(".pdf"):
        fname = safe_name(label) + ".pdf"

    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / fname
    n = 2
    while target.exists():
        target = out_dir / f"{Path(fname).stem} ({n}).pdf"
        n += 1
    target.write_bytes(content)
    return target


def run_downloader(username, password, log_cb, prog_cb):
    log_cb("تسجيل الدخول...")
    s = login(username, password)
    learner = get_learner_name(s, username)
    log_cb(f"المتعلم: {learner}")

    courses = list_courses(s)
    log_cb(f"المقررات المكتشفة: {len(courses)}")
    if not courses:
        raise RuntimeError("لم يُعثر على مقررات.")

    base = get_base_dir() / learner
    total = 0
    for i, (url, name) in enumerate(courses.items(), 1):
        prog_cb(f"{i}/{len(courses)} — {name}")
        try:
            assignments = find_assignments(s, url)
            for href, label in assignments.items():
                out = download_pdf(s, href, base / name, label)
                if out:
                    total += 1
                    log_cb(f"✓ {name} / {out.name}")
                else:
                    log_cb(f"✗ لم يُنزّل: {label}")
        except Exception as e:
            log_cb(f"خطأ في {name}: {e}")

    log_cb(f"انتهى — {total} ملفاً في:\n{base}")
    return total, str(base)


def main(page: ft.Page):
    page.title = "ONEFD Downloader"
    page.theme_mode = ft.ThemeMode.LIGHT
    page.scroll = ft.ScrollMode.AUTO
    page.padding = 20
    try:
        page.rtl = True
    except Exception:
        pass

    u_field = ft.TextField(label="اسم المستخدم", autofocus=True)
    p_field = ft.TextField(label="كلمة المرور", password=True, can_reveal_password=True)
    status = ft.Text("", size=14, color=ft.Colors.BLUE_GREY_700)
    logs = ft.TextField(multiline=True, min_lines=14, readOnly=True, text_size=12)
    btn = ft.ElevatedButton("تحميل الفروض", icon=ft.Icons.DOWNLOAD)

    def run_task(e):
        u = (u_field.value or "").strip()
        p = p_field.value or ""
        if not u or not p:
            status.value = "أدخل اسم المستخدم وكلمة المرور"
            status.color = ft.Colors.RED
            page.update()
            return

        btn.disabled = True
        logs.value = ""
        status.value = "بدء..."
        status.color = ft.Colors.BLUE_GREY_700
        page.update()

        def log(msg):
            logs.value += msg + "\n"
            page.update()

        def prog(msg):
            status.value = msg
            page.update()

        def worker():
            try:
                total, path = run_downloader(u, p, log, prog)
                status.value = f"✓ تم: {total} ملفاً"
                status.color = ft.Colors.GREEN_700
            except Exception as ex:
                status.value = f"✗ خطأ: {ex}"
                status.color = ft.Colors.RED
                logs.value += f"\n{ex}\n"
            finally:
                btn.disabled = False
                page.update()

        threading.Thread(target=worker, daemon=True).start()

    btn.on_click = run_task

    page.add(
        ft.Column(
            [
                ft.Text("ONEFD Auto Downloader", size=22, weight=ft.FontWeight.BOLD,
                        color=ft.Colors.GREEN_800),
                ft.Text("تحميل فروض PDF تلقائياً من فضاء المعلام", size=13,
                        color=ft.Colors.GREY_700),
                ft.Divider(),
                u_field,
                p_field,
                btn,
                status,
                logs,
            ],
            spacing=10,
        )
    )


if __name__ == "__main__":
    ft.app(target=main)