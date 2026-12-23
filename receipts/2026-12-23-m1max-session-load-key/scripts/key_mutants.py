"""Mutants of the key code; each must fail test_ane_session_idx or test_ane_content_key."""
import pathlib, subprocess, sys
tools = pathlib.Path(sys.argv[1]) / "tools"
S, H = tools / "ane-session.c", tools / "ane_content_key.h"
orig = {S: S.read_text(), H: H.read_text()}
M = [
    ("key ignores the file", S, "*out = ane_xxh64(map, (size_t)st.st_size);", "*out = 1;"),
    ("key is the size only", S, "*out = ane_xxh64(map, (size_t)st.st_size);", "*out = (uint64_t)st.st_size;"),
    ("key covers the first page only", S, "*out = ane_xxh64(map, (size_t)st.st_size);", "*out = ane_xxh64(map, 4096);"),
    ("key drops the tail", S, "*out = ane_xxh64(map, (size_t)st.st_size);", "*out = ane_xxh64(map, (size_t)st.st_size & ~(size_t)127);"),
    ("key is the inode", S, "*out = ane_xxh64(map, (size_t)st.st_size);", "*out = (uint64_t)st.st_ino;"),
    ("no fallback for an unmappable file", S, "	if (read_file_all(path, &buf, &size))\n		return -1;\n	*out = ane_xxh64(buf", "	return -1;\n	if (read_file_all(path, &buf, &size))\n		return -1;\n	*out = ane_xxh64(buf"),
    ("lane rotate 31 -> 30", H, "in * ANE_XXH_P2, 31)", "in * ANE_XXH_P2, 30)"),
    ("length not mixed in", H, "	h += (uint64_t)len;\n", ""),
    ("1-byte tail skipped", H, "for (; left; p++, left--) {", "for (; left > 1; p++, left--) {"),
    ("lane d dropped", H, "ane_xxh_rotl(c, 12) + ane_xxh_rotl(d, 18)", "ane_xxh_rotl(c, 12)"),
    ("no final mix", H, "	h ^= h >> 32;\n", ""),
]
def verdict():
    b = subprocess.run(["make", "test_ane_session_idx", "test_ane_content_key"], cwd=tools, capture_output=True, text=True, check=False)
    if b.returncode:
        return "BUILD-ERROR " + b.stderr[-200:]
    v = [subprocess.run(["./" + t], cwd=tools, capture_output=True, timeout=60, check=False).returncode for t in ("test_ane_session_idx", "test_ane_content_key")]
    return "pass" if v == [0, 0] else f"killed (idx rc={v[0]}, key rc={v[1]})"
print("control:", verdict())
try:
    for name, f, a, b in M:
        assert orig[f].count(a) == 1, name
        f.write_text(orig[f].replace(a, b))
        print(f"{name}: {verdict()}")
        f.write_text(orig[f])
finally:
    for f, t in orig.items():
        f.write_text(t)
