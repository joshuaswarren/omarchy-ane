"""key_mutants.py TREE: mutants of the key code; each must fail one of the three host tests."""
import pathlib
import subprocess
import sys

tools = pathlib.Path(sys.argv[1]) / "tools"
S, H = tools / "ane-session.c", tools / "ane_content_key.h"
orig = {S: S.read_text(), H: H.read_text()}
END = "*out = ane_xxh64_end(&state, buf + taken, have - taken);"
M = [
    ("LOAD key without the port file", S, "(unsigned long long)ha, (unsigned long long)hp);", "(unsigned long long)ha, 0ull);"),
    ("LOAD key without the program", S, "(unsigned long long)ha, (unsigned long long)hp);", "0ull, (unsigned long long)hp);"),
    ("key ignores the file", S, END, END.replace("ane_xxh64_end", "0 * ane_xxh64_end")),
    ("key covers the first piece only", S, "	} while (got > 0);\n	close(fd);", "	} while (0);\n	close(fd);"),
    ("key drops the rest", S, END, "*out = ane_xxh64_end(&state, buf + taken, 0);"),
    ("key covers the last piece only", S, "		taken = ane_xxh64_blocks(&state, buf, have);", "		ane_xxh64_init(&state);\n		taken = ane_xxh64_blocks(&state, buf, have);"),
    ("the file is mapped", S, "	ane_xxh64_init(&state);\n	do {", "	munmap(mmap(NULL, 1, PROT_READ, MAP_PRIVATE, fd, 0), 1);\n	ane_xxh64_init(&state);\n	do {"),
    ("lane rotate 31 -> 30", H, "in * ANE_XXH_P2, 31)", "in * ANE_XXH_P2, 30)"),
    ("length not mixed in", H, "	h += s->len + left;\n", ""),
    ("1-byte rest skipped", H, "for (; left; p++, left--) {", "for (; left > 1; p++, left--) {"),
    ("no final mix", H, "	h ^= h >> 32;\n", ""),
]
TESTS = ("test_ane_session_idx", "test_ane_session_cache", "test_ane_content_key")


def verdict():
    b = subprocess.run(["make", "-B", *TESTS], cwd=tools, capture_output=True, text=True, check=False)
    if b.returncode:
        return "BUILD-ERROR " + b.stderr[-300:]
    codes = [subprocess.run(["./" + t], cwd=tools, capture_output=True, timeout=60, check=False).returncode for t in TESTS]
    return "SURVIVED" if codes == [0, 0, 0] else "killed by " + ", ".join(t for t, c in zip(TESTS, codes) if c)


print("control:", "pass" if verdict() == "SURVIVED" else "FAIL")
try:
    for name, f, a, b in M:
        assert orig[f].count(a) == 1, name
        f.write_text(orig[f].replace(a, b))
        print(f"{name}: {verdict()}")
        f.write_text(orig[f])
finally:
    for f, t in orig.items():
        f.write_text(t)
