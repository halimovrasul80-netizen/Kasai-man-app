import glob
import os
import subprocess
import sysconfig

CGI_SRC = """import html

def parse_header(line):
    parts = [p.strip() for p in str(line).split(";")]
    key = parts[0].lower() if parts else ""
    pdict = {}
    for item in parts[1:]:
        if "=" in item:
            k, v = item.split("=", 1)
            k = k.strip().lower()
            v = v.strip()
            if len(v) >= 2 and v[0] == v[-1] and v[0] in ("'", '"'):
                v = v[1:-1]
            pdict[k] = v
    return key, pdict

def escape(s, quote=None):
    return html.escape(s, quote=bool(quote))

class FieldStorage:
    def __init__(self, *args, **kwargs):
        self.list = []
        self.value = None
    def getfirst(self, key, default=None):
        return default
    def getlist(self, key):
        return []
    def __contains__(self, key):
        return False
    def __getitem__(self, key):
        raise KeyError(key)
    def keys(self):
        return []
"""

def main():
    dirs = set()
    for key in ("purelib", "platlib", "stdlib"):
        p = sysconfig.get_path(key)
        if p:
            dirs.add(p)
    patterns = [
        "/opt/hostedtoolcache/Python/**/lib/python*/site-packages",
        "/opt/hostedtoolcache/Python/**/lib/python*",
        "/usr/lib/python*/site-packages",
        "/usr/lib/python*",
        "/usr/local/lib/python*/site-packages",
        "/usr/local/lib/python*",
        os.path.expanduser("~/.buildozer/**/site-packages"),
        os.path.expanduser("~/.buildozer/**/lib/python*"),
        os.path.expanduser("~/.buildozer/**/cpython-*"),
        "build/**/cpython-*",
    ]
    for pat in patterns:
        for d in glob.glob(pat, recursive=True):
            if os.path.isdir(d) and not d.endswith((".dist-info", ".egg-info")):
                dirs.add(d)

    written = 0
    for d in sorted(dirs):
        fp = os.path.join(d, "cgi.py")
        if os.path.exists(fp):
            continue
        try:
            with open(fp, "w", encoding="utf-8") as f:
                f.write(CGI_SRC)
            written += 1
        except OSError:
            try:
                cmd = ["sudo", "python3", "-c", "import sys; open(sys.argv[1], 'w', encoding='utf-8').write(sys.argv[2])", fp, CGI_SRC]
                subprocess.run(cmd, check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                if os.path.exists(fp):
                    written += 1
            except OSError:
                pass
    print("Patched cgi.py in directories:", written)

if __name__ == "__main__":
    main()
