#!/bin/sh
# test_pmp_dt_install.sh: the device tree check and guard of packaging/arch/omarchy-ane-pmp-dt (the single copy in its .install),
# against small device trees built here with dtc: one the overlay was written for (pmp node present but disabled, pmp-v2-report
# node present), one with the pmp node missing, one without the report node.
# Checks: the check passes and fails accordingly; post_install keeps the overlay file on the good tree and removes it on a bad one
# (libalpm does not abort an installation when a scriptlet fails, so removal after extraction is the enforcement); an
# already-enabled node also passes (the overlay writes the same word).
# usage: sh tools/test_pmp_dt_install.sh   (from the repository root; needs dtc and fdtget)
set -u
cd "$(dirname "$0")/.." || exit 2
command -v dtc > /dev/null 2>&1 && command -v fdtget > /dev/null 2>&1 || { echo "test_pmp_dt_install: needs dtc and fdtget; skipped"; exit 0; }
INSTALL=packaging/arch/omarchy-ane-pmp-dt/omarchy-ane-pmp-dt.install
T=$(mktemp -d)
fails=0
mk() { # mk <pmp status or "missing"> <with report node 0/1> <out>
	_pmp='pmp@28e700000 {
			compatible = "apple,t6000-pmp-v2";
			reg = <0x2 0x8e700000 0x0 0x100000 0x2 0x8ec00000 0x0 0x4000>;
			mboxes = <0x38>;
			status = "SSTATUS";
		};'
	[ "$1" = missing ] && _pmp=''
	_rep=''
	[ "$2" = 1 ] && _rep='pmp_report@28e3c0000 {
			compatible = "apple,t6000-pmp-v2-report";
			reg = <0x2 0x8e3c0000 0x0 0x20000>;
			reg-names = "report";
			status = "okay";
		};'
	cat > "$T/t.dts" << EOF
/dts-v1/;
/ {
	soc {
		ane@285c04000 {
			compatible = "apple,t6000-ane";
			reg = <0x2 0x85c04000 0x0 0x24000>;
			reg-names = "engine";
			status = "okay";
		};
		${_pmp}
		${_rep}
	};
};
EOF
	sed -i "s/SSTATUS/$1/" "$T/t.dts"
	dtc -q -I dts -O dtb -o "$3" "$T/t.dts"
}
mk disabled 1 "$T/good.dtb"
mk okay 1 "$T/enabled.dtb"
mk missing 1 "$T/nopmp.dtb"
mk disabled 0 "$T/noreport.dtb"
export OMARCHY_ANE_PMP_OVERLAY="$T/overlay.dtbo"
# the scriptlet functions only (the install file has no top-level commands)
. "./$INSTALL"
check() { # check <name> <condition result 0/1>
	if [ "$2" = 0 ]; then echo "ok   $1"; else echo "FAIL $1"; fails=$((fails + 1)); fi
}
OMARCHY_ANE_PMP_DTBS="$T/good.dtb" _pmp_check > /dev/null 2>&1
check "check passes on the tree the overlay was written for" $?
OMARCHY_ANE_PMP_DTBS="$T/enabled.dtb" _pmp_check > /dev/null 2>&1
check "check passes on a tree whose node is already enabled" $?
OMARCHY_ANE_PMP_DTBS="$T/nopmp.dtb" _pmp_check > /dev/null 2>&1
[ $? != 0 ]
check "check fails on a tree without the pmp node" $?
OMARCHY_ANE_PMP_DTBS="$T/noreport.dtb" _pmp_check > /dev/null 2>&1
[ $? != 0 ]
check "check fails on a tree without the pmp-v2-report node" $?
echo overlay > "$OMARCHY_ANE_PMP_OVERLAY"
OMARCHY_ANE_PMP_DTBS="$T/good.dtb" post_install > /dev/null 2>&1
[ -e "$OMARCHY_ANE_PMP_OVERLAY" ]
check "post_install keeps the overlay on a matching tree" $?
OMARCHY_ANE_PMP_DTBS="$T/nopmp.dtb" post_install > /dev/null 2>&1
[ ! -e "$OMARCHY_ANE_PMP_OVERLAY" ]
check "post_install removes the overlay on a mismatching tree" $?
echo overlay > "$OMARCHY_ANE_PMP_OVERLAY"
OMARCHY_ANE_PMP_DTBS="$T/nopmp.dtb" post_upgrade > /dev/null 2>&1
[ ! -e "$OMARCHY_ANE_PMP_OVERLAY" ]
check "post_upgrade removes the overlay on a mismatching tree" $?
echo overlay > "$OMARCHY_ANE_PMP_OVERLAY"
OMARCHY_ANE_PMP_DTBS="$T/noreport.dtb" _pmp_guard > /dev/null 2>&1
[ ! -e "$OMARCHY_ANE_PMP_OVERLAY" ]
check "--guard removes the overlay on a mismatching tree" $?
# The shipped /usr/bin/omarchy-ane-pmp-check is what the PKGBUILD's package()
# builds: the same BEGIN-CHECK..END-CHECK sed extraction and the same argument
# wrapper. Rebuild it here exactly as package() does, so a broken marker or a
# renamed function fails this test instead of shipping a package with no guard.
{
	echo '#!/bin/sh'
	sed -n '/^# BEGIN-CHECK$/,/^# END-CHECK$/p' "$INSTALL"
	cat << 'EOF'
case "${1:-}" in
--guard) _pmp_guard ;;
*) _pmp_check ;;
esac
EOF
} > "$T/omarchy-ane-pmp-check"
chmod +x "$T/omarchy-ane-pmp-check"
echo overlay > "$OMARCHY_ANE_PMP_OVERLAY"
OMARCHY_ANE_PMP_DTBS="$T/good.dtb" "$T/omarchy-ane-pmp-check" > /dev/null 2>&1
check "extracted script passes the check on a matching tree" $?
OMARCHY_ANE_PMP_DTBS="$T/nopmp.dtb" "$T/omarchy-ane-pmp-check" --guard > /dev/null 2>&1
[ ! -e "$OMARCHY_ANE_PMP_OVERLAY" ]
check "extracted script --guard removes the overlay on a mismatching tree" $?
rm -rf "$T"
if [ "$fails" != 0 ]; then echo "test_pmp_dt_install: $fails failure(s)"; exit 1; fi
echo "test_pmp_dt_install: all checks passed"
