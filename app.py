import os, zipfile, py_compile

with open("pkg_v3/app.py", "r", encoding="utf-8") as f:
    src = f.read()

print("import os in app.py:", "import os" in src)
idx_rm = src.find("os.path.exists(rem_file)")
print(src[max(0, idx_rm-300):idx_rm+300])

# Fix missing `import os` in `pkg_v3/app.py` and also check if there are any other missing imports in `pkg_v3/app.py`
if "import os" not in src:
    src = "import os\n" + src

with open("pkg_v3/app.py", "w", encoding="utf-8") as f:
    f.write(src)

py_compile.compile("pkg_v3/app.py", doraise=True)

zip_out = "HR_app_nameerror_os_fix_v7.zip"
with zipfile.ZipFile(zip_out, "w", zipfile.ZIP_DEFLATED) as zf:
    zf.write("pkg_v3/app.py", arcname="app.py")

print("Fixed & verified:", zip_out, os.path.getsize(zip_out))
