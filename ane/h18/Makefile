# SPDX-License-Identifier: GPL-2.0-only OR MIT
# OPT-IN EXPERIMENTAL module for the H18 ANE0 of the T8152 (Mac mini M6). Not part of "make all", not autoloaded.
# Build against the M6 kernel tree on a build host (not the lab CT), by hand:
#   make KERNELDIR=<kernel tree or its out dir> ARCH=arm64 LLVM=1 modules
# The userspace sim needs only a C compiler:
#   make sim-test                    positive controls
#   make sim-negative-psd-never      sim-negative-psd-wrong   sim-negative-dt   sim-negative-args
#   make sim-mutation-noconfirm      sim-mutation-nowindow    sim-mutation-noundo   sim-mutation-noack   sim-mutation-nogate
#   make sim-all                     everything above
ifneq ($(KERNELRELEASE),)
	obj-m := ane_h18.o
	ane_h18-objs := ane_h18_main.o ane_h18_soc.o ane_h18_dt.o
	ccflags-y += -I$(src)
else
	KERNELDIR ?= /lib/modules/$(shell uname -r)/build
	PWD := $(shell pwd)

SIM_CC ?= cc
SIM_CFLAGS ?= -g -O0 -Wall -Wextra -Werror=return-type -std=gnu11 -pthread -DSIM

default: modules

modules:
	$(MAKE) -C $(KERNELDIR) M=$(PWD) modules

sim/sim_h18: sim/sim_harness.c sim/shim.h ane_h18_main.c ane_h18_soc.c ane_h18.h ane_h18_dt.h ane_h18_progtab.h ane_h18_res_uapi.h
	$(SIM_CC) $(SIM_CFLAGS) -I sim -I sim/inc -I sim/inc/drm -o $@ sim/sim_harness.c

sim/sim_dt_pmp: sim/test_dt_pmp.c ane_h18_dt.c ane_h18_dt.h ane_h18_dt_data.h ane_h18_dt_boot_data.h ane_h18_dt_t8132_data.h
	$(SIM_CC) $(SIM_CFLAGS) -I sim -o $@ sim/test_dt_pmp.c

# the arm64 overlay blob must reach of_overlay_fdt_apply 8-byte aligned (the FDT magic is read as
# a word); the x86-64 sim build aligns it by chance, so only this grep proves the attribute stays
sim-dt-align-check:
	@for f in ane_h18_dt_t8132_data.h:ane_h18_dt_t8132_blob ane_h18_dt_data.h:ane_h18_dt_blob ane_h18_dt_boot_data.h:ane_h18_dt_boot_blob; do \
		h=$${f%%:*}; b=$${f##*:}; \
		grep -q "$$b\[\] __attribute__((aligned(8)))" $$h || \
			{ echo "SIM-DT-ALIGN BAD: $$b is missing its 8-byte alignment attribute"; exit 1; }; \
	done
	@echo 'SIM-DT-ALIGN OK: all overlay blobs carry 8-byte alignment'

sim-dt-pmp: sim/sim_dt_pmp sim-dt-align-check
	./sim/sim_dt_pmp

sim/sim_dt_lifecycle: sim/test_dt_lifecycle.c ane_h18_dt.c ane_h18_dt.h ane_h18_dt_data.h ane_h18_dt_boot_data.h ane_h18_dt_t8132_data.h
	$(SIM_CC) $(SIM_CFLAGS) -I sim -o $@ sim/test_dt_lifecycle.c

sim-dt-lifecycle: sim/sim_dt_lifecycle
	@timeout 30s ./sim/sim_dt_lifecycle

sim/sim_dt_boot_profile: sim/test_dt_boot_profile.c ane_h18_dt.c ane_h18_dt.h ane_h18_dt_data.h ane_h18_dt_boot_data.h ane_h18_dt_t8132_data.h
	$(SIM_CC) $(SIM_CFLAGS) -I sim -o $@ sim/test_dt_boot_profile.c

sim-dt-boot-profile: sim/sim_dt_boot_profile
	@timeout 30s ./sim/sim_dt_boot_profile

.PHONY: sim-resident-streams
sim-resident-streams: sim/sim_h18
	./sim/sim_h18 pos-resident-streams

sim-test: sim-resident-streams
	./sim/sim_h18 pos

sim-negative-psd-never: sim/sim_h18
	./sim/sim_h18 neg-psd-never

sim-negative-psd-wrong: sim/sim_h18
	./sim/sim_h18 neg-psd-wrong

sim-negative-dt: sim/sim_h18
	./sim/sim_h18 neg-dt

sim-matvec-check:
	python3 sim/test_matvec_check.py

sim-negative-args: sim/sim_h18
	./sim/sim_h18 neg-args

sim-negative-boot: sim/sim_h18
	./sim/sim_h18 neg-boot

sim-positive-reads-single: sim/sim_h18
	./sim/sim_h18 pos-reads-single

sim-positive-reads: sim/sim_h18
	./sim/sim_h18 pos-reads-single
	./sim/sim_h18 pos-reads

sim-negative-reads: sim/sim_h18
	./sim/sim_h18 neg-reads

# stage=reads: the pwrstate identity of the power-domains cells is not checked (a shifted base dtb would power a foreign domain)
sim-mutation-nopwrstateid:
	$(call mutant,nopwrstateid,s/of_device_is_compatible(pd_np$(COMMA) "apple,t6050-pmgr-pwrstate") ||/1 \/* NEG: pwrstate identity not checked *\/ ||/,NEG: pwrstate identity not checked,neg-reads)

# the power-domains phandle targets are never resolved
sim-mutation-novotecheck:
	$(call mutant,novotecheck,s/pd_np = of_find_node_by_phandle(ph);/pd_np = NULL; \/* NEG: target never resolved *\//,NEG: target never resolved,neg-reads)

# the multi-domain claims are skipped and a device get_sync fakes the vote
sim-mutation-nopdattach:
	$(call mutant,nopdattach,s/if (ane->pd_count > 1) {/if (0) { \/* NEG: claims never attached *\//,NEG: claims never attached,pos-reads)

# Mutation controls: build a copy of the real module with one sed edit and REQUIRE the named harness mode to fail it.
# $(call mutant,<name>,<sed script>,<marker>,<harness mode>)
COMMA := ,
define mutant
	rm -rf /tmp/ane_h18-$(1) && mkdir -p /tmp/ane_h18-$(1)
	cp -r sim /tmp/ane_h18-$(1)/sim
	cp ane_h18_main.c ane_h18_soc.c ane_h18.h ane_h18_dt.h ane_h18_fwload.h ane_h18_fw_pins.h ane_h18_fw_layout.h ane_h18_progtab.h ane_h18_res_uapi.h /tmp/ane_h18-$(1)/
	sed '$(2)' ane_h18_main.c > /tmp/ane_h18-$(1)/ane_h18_main.c
	grep -q '$(3)' /tmp/ane_h18-$(1)/ane_h18_main.c
	$(SIM_CC) $(SIM_CFLAGS) -I /tmp/ane_h18-$(1)/sim -I /tmp/ane_h18-$(1)/sim/inc -I /tmp/ane_h18-$(1)/sim/inc/drm -o /tmp/ane_h18-$(1)/sim_h18 /tmp/ane_h18-$(1)/sim/sim_harness.c
	@/tmp/ane_h18-$(1)/sim_h18 $(4) > /tmp/ane_h18-$(1)/run.log 2>&1; \
	s=$$?; \
	echo "--- $(1) mutant harness tail ---"; tail -3 /tmp/ane_h18-$(1)/run.log; \
	if [ $$s -eq 0 ]; then echo "SIM-MUT-$(1) BAD: mutant PASSED the harness (the harness does not discriminate)"; exit 1; \
	else echo "SIM-MUT-$(1) OK: mutant FAILS the harness"; fi
endef

define mutant_progtab
	rm -rf /tmp/ane_h18-$(1) && mkdir -p /tmp/ane_h18-$(1)
	cp -r sim /tmp/ane_h18-$(1)/sim
	cp ane_h18_main.c ane_h18_soc.c ane_h18.h ane_h18_dt.h ane_h18_fwload.h ane_h18_fw_pins.h ane_h18_fw_layout.h ane_h18_progtab.h ane_h18_res_uapi.h /tmp/ane_h18-$(1)/
	sed '$(2)' ane_h18_progtab.h > /tmp/ane_h18-$(1)/ane_h18_progtab.h
	grep -q '$(3)' /tmp/ane_h18-$(1)/ane_h18_progtab.h
	$(SIM_CC) $(SIM_CFLAGS) -I /tmp/ane_h18-$(1)/sim -I /tmp/ane_h18-$(1)/sim/inc -I /tmp/ane_h18-$(1)/sim/inc/drm -o /tmp/ane_h18-$(1)/sim_h18 /tmp/ane_h18-$(1)/sim/sim_harness.c
	@/tmp/ane_h18-$(1)/sim_h18 $(4) > /tmp/ane_h18-$(1)/run.log 2>&1; \
	s=$$?; \
	echo "--- $(1) mutant harness tail ---"; tail -3 /tmp/ane_h18-$(1)/run.log; \
	if [ $$s -eq 0 ]; then echo "SIM-MUT-$(1) BAD: mutant PASSED the harness (the harness does not discriminate)"; exit 1; \
	else echo "SIM-MUT-$(1) OK: mutant FAILS the harness"; fi
endef

# stage=power runs without confirm_power=1
sim-mutation-noconfirm:
	$(call mutant,noconfirm,s/if (!confirm_power) {/if (0 \/* NEG: confirm_power ignored *\/) {/,NEG: confirm_power ignored,pos)

# the window check against the SoC row is skipped
sim-mutation-nowindow:
	$(call mutant,nowindow,s/if (res.start != pa || resource_size(\&res) != size) {/if (0 \/* NEG: window check skipped *\/) {/,NEG: window check skipped,neg-dt)

# a failed request does not put the acknowledged slots back to state 6
sim-mutation-noundo:
	$(call mutant,noundo,/^static int ane_h18_psd_up/$(COMMA)/^}/ s/ane_h18_psd_off(ane);/\/* NEG: no undo *\//,NEG: no undo,neg-psd-never)

# the acknowledged state is not compared with the requested one
sim-mutation-noack:
	$(call mutant,noack,s/if ((status \& ANE_H18_PSD_STATE_MASK) == state) {/if (1 \/* NEG: state not compared *\/) {/,NEG: state not compared,neg-psd-wrong)

# the request returns right after the write, without waiting for the acknowledge
sim-mutation-nogate:
	$(call mutant,nogate,s/writel(state$(COMMA) ane->psd\[i\] + ANE_H18_PSD_REQUEST);/writel(state$(COMMA) ane->psd[i] + ANE_H18_PSD_REQUEST); return 0; \/* NEG: no wait *\//,NEG: no wait,neg-psd-never)

# stage=boot runs without confirm_boot=1
sim-mutation-noconfirmboot:
	$(call mutant,noconfirmboot,s/if (!confirm_power || !confirm_boot) {/if (!confirm_power) {/,if (!confirm_power) {,neg-boot)

# stage=boot starts the core without comparing IORVBAR with the value iBoot leaves
NOPRE_SED := s/!= s->rvbar_expect) {/!= s->rvbar_expect \&\& 0 \/* NEG: IORVBAR not compared *\/) {/
sim-mutation-nopreflight:
	$(call mutant,nopreflight,$(NOPRE_SED),NEG: IORVBAR not compared,neg-boot)

# stage=boot never clears RUN again
sim-mutation-nohalt:
	$(call mutant,nohalt,s/writel(ctrl \& ~ANE_H18_CPU_RUN, ane->asc + ANE_H18_ASC_CPU_CONTROL);/\/* NEG: RUN never cleared *\//,NEG: RUN never cleared,pos)

# the boot stage ignores domain_down: ANE registers are touched after a failed recovery psd_up
sim-mutation-nodomaingate:
	$(call mutant,nodomaingate,s/if (ane->domain_down) {/if (0) { \/* NEG: domain_down ignored *\//,NEG: domain_down ignored,pos)

# the post-failure readers ignore domain_down: the channel snapshot reads IPI pending on the powered-off domain
sim-mutation-nosnapguard:
	$(call mutant,nosnapguard,s/ane_h18_domain_gone(ane)/0 \&\& ane_h18_domain_gone(ane) \/* NEG: the snapshot reads on a dead domain *\//,NEG: the snapshot reads on a dead domain,pos)

# the RTKit reply is written without looking at the inbox credits
sim-mutation-nocredit:
	$(call mutant,nocredit,s/if (!(st \& 0xf00))/if (0 \/* NEG: credit ignored *\/)/,NEG: credit ignored,pos)

# the reply is written to RX, the half the firmware's message came from
sim-mutation-wronghalf:
	$(call mutant,wronghalf,s/ane_h18_po_store16(ane->mbox + chan_off + ANE_H18_PO_TX$(COMMA) r);/ane_h18_po_store16(ane->mbox + chan_off + ANE_H18_PO_RX$(COMMA) r); \/* NEG: wrong half *\//,NEG: wrong half,pos)

# a HELLO whose version range excludes 12 is answered anyway
sim-mutation-nover:
	$(call mutant,nover,s/if (minv > ANE_H18_RTK_VERSION || maxv < ANE_H18_RTK_VERSION) {/if (0 \/* NEG: version not checked *\/) {/,NEG: version not checked,pos)

# read_dart is allowed with one PSD slot
sim-mutation-dartgate:
	$(call mutant,dartgate,s/if (read_dart \&\& !ane->kpsd \&\& psd_slots != ANE_H18_NPSD) {/if (0 \/* NEG: DART gate off *\/) {/,NEG: DART gate off,neg-boot)

# rtkit_hello is allowed without alias_mbox
sim-mutation-hellogate:
	$(call mutant,hellogate,s/if (rtkit_hello \&\& !alias_mbox) {/if (0 \/* NEG: hello gate off *\/) {/,NEG: hello gate off,neg-boot)

# the firmware is mapped without the kernel-powered node (map_fw allowed with the module's own PSD requests)
sim-mutation-mapgate:
	$(call mutant,mapgate,s/if (map_fw \&\& !ane->kpsd) {/if (0 \/* NEG: map gate off *\/) {/,NEG: map gate off,neg-boot)

# the RUN write comes before the firmware map (the maps move behind the RUN comment)
sim-mutation-nofail:
	$(call mutant,nofail,s/ane_h18_result(ane$(COMMA) "boot"$(COMMA) "FAIL"$(COMMA) "fw-map-failed");/\/* NEG: map failure ignored *\/ ret = 0;/,NEG: map failure ignored,neg-boot)

# a failed second map leaves the first mapped, the domain attached
sim-mutation-noundomap:
	$(call mutant,noundomap,s/for (i = 0; i < nmapped; i++)/for (i = 0; i < 0 \&\& nmapped; i++) \/* NEG: no unmap *\//,NEG: no unmap,neg-boot)

# the runtime PM reference is never released after a clean stop
sim-mutation-norpmput:
	$(call mutant,norpmput,s/pm_runtime_put(ane->dev);/\/* NEG: no put *\//,NEG: no put,pos)

# the shutdown handshake is skipped
sim-mutation-nostop:
	$(call mutant,nostop,s/if (rtkit_stop \&\& ane->rtk_ap_on) {/if (0 \/* NEG: no shutdown *\/) {/,NEG: no shutdown,pos)

# AP power ON is sent for any IOP power acknowledgement, whatever its state
sim-mutation-noackstate:
	$(call mutant,noackstate,s/!ane->rtk_ap_sent \&\& (msg0 \& 0xff) == ANE_H18_RTK_PWR_ON/!ane->rtk_ap_sent \&\& 1 \/* NEG: ack state ignored *\//,NEG: ack state ignored,pos)

# a state 6 request that is not acknowledged does not fail the stage
sim-mutation-nostate6:
	$(call mutant,nostate6,s/if (!keep_on \&\& ane_h18_psd_off(ane)) {/if (!keep_on \&\& (ane_h18_psd_off(ane)$(COMMA) 0)) { \/* NEG: state 6 ack ignored *\//,NEG: state 6 ack ignored,neg-psd-never)

# the stage reports PASS although the shutdown was not acknowledged
sim-mutation-noshutfail:
	$(call mutant,noshutfail,s/if (rtkit_stop \&\& !(ane->rtk_ap_on \&\& ane->rtk_ap_acked \&\& ane->rtk_iop_acked)) {/if (0 \/* NEG: shutdown result ignored *\/) {/,NEG: shutdown result ignored,pos)

# a message that finds no free TX slot is dropped instead of queued
sim-mutation-noqueue:
	$(call mutant,noqueue,s/ane->rtk_txq\[ane->rtk_txq_n++\] = msg0;/(void)msg0; \/* NEG: message dropped *\//,NEG: message dropped,pos)

# the wake word is never written
sim-mutation-hsnowake:
	$(call mutant,hsnowake,s/ane_h18_scratch_write(ane, 7, ANE_H18_HS_WAKE);/(void)0; \/* NEG: no wake *\//,NEG: no wake,pos)

# the high half of the block address is not published
sim-mutation-hsnohigh:
	$(call mutant,hsnohigh,s/ane_h18_scratch_write(ane, 1, (u32)(pub >> 32));/ane_h18_scratch_write(ane, 1, 0); \/* NEG: high half lost *\//,NEG: high half lost,pos)

# the surfaces are never freed
sim-mutation-hsnofree:
	$(call mutant,hsnofree,s/^\t\tane_h18_hs_free(ane);\t\/\* only after.*/\t\t\/* NEG: surfaces leaked *\//,NEG: surfaces leaked,pos)

# the owned firmware unmap runs before the handshake surfaces free (the review order bug)
sim-mutation-hsunmapfirst:
	$(call mutant,hsunmapfirst,s|^\t\tane_h18_hs_free(ane);\t/\* only after.*|\t\tif (owned_fw) ane_h18_unmap_owned_firmware(ane);\n\t\tane_h18_hs_free(ane);\t/* only after the core stopped */|,if (owned_fw) ane_h18_unmap_owned_firmware(ane);,pos)

# the fixed-IOVA bound loses its overflow clauses
sim-mutation-hsnoiovaoverflow:
	$(call mutant,hsnoiovaoverflow,s$(COMMA) || at >= 0xe0000000ULL$(COMMA)$(COMMA); s$(COMMA)if (sz > 0xe0000000ULL - at)$(COMMA)if (0)$(COMMA),if (0),pos)

# owned_fw=1 together with hs_prog=1 is allowed again
sim-mutation-hsownedprogrefuse:
	$(call mutant,hsownedprogrefuse,s$(COMMA)if (owned_fw && hs_prog) {$(COMMA)if (0) {$(COMMA),if (0) {,pos)

# the fixed aliases free without unmapping
sim-mutation-hsnoaliasunmap:
	$(call mutant,hsnoaliasunmap,s/un = ane->domain ? iommu_unmap(ane->domain$(COMMA) b->iova$(COMMA) b->size) : b->size;/un = b->size;/,un = b->size;,pos)

sim-mutation-hsnodmawindrop:
	$(call mutant,hsnodmawindrop,s/size_t un = iommu_unmap(dom$(COMMA) b->dma$(COMMA) b->size);/size_t un = b->size;/,size_t un = b->size;,pos)

# a failed alias page map leaves the earlier pages of that buffer mapped
sim-mutation-hsnoaliasrollback:
	$(call mutant,hsnoaliasrollback,s/un = iommu_unmap(dom$(COMMA) at$(COMMA) off);/if (0) un = iommu_unmap(dom$(COMMA) at$(COMMA) off);/,if (0) un = iommu_unmap,pos)

# the answer is judged by READY alone, which is there before the wake
sim-mutation-hsbys7:
	$(call mutant,hsbys7,s/if (table != pub \&\& cur\[2\] == ANE_H18_HS_READY) {/if (cur[2] == ANE_H18_HS_READY) { \/* NEG: judged by S7 *\//,NEG: judged by S7,pos)

# RETAIN_MEM runs for an unprivileged caller
sim-mutation-retainmemnocap:
	$(call mutant,retainmemnocap,s/if (!capable(CAP_SYS_ADMIN))/if (0 \/* NEG: RETAIN_MEM cap gate off *\/)/,NEG: RETAIN_MEM cap gate off,pos)

# SCRATCH0 at 0x21 or above does not stop the handshake
sim-mutation-hsnoreqgate:
	$(call mutant,hsnoreqgate,s/if (w\[0\] >= ANE_H18_HS_REQ_LIMIT) {/if (0 \/* NEG: request gate off *\/) {/,NEG: request gate off,pos)

# a huge firmware request is allocated
sim-mutation-hsnolimit:
	$(call mutant,hsnolimit,s/if (ipc_size > ANE_H18_HS_IPC_MAX || heap_size > ANE_H18_HS_HEAP_MAX) {/if (0 \/* NEG: size limits off *\/) {/,NEG: size limits off,pos)

# the segments go into a new domain instead of the default one
sim-mutation-hsowndom:
	$(call mutant,hsowndom,s/dom = iommu_get_domain_for_dev(ane->dev);/dom = iommu_paging_domain_alloc(ane->dev); \/* NEG: own domain *\//,NEG: own domain,pos)

# the DMA mask is too small for the DART aperture
sim-mutation-hsmask:
	$(call mutant,hsmask,s/DMA_BIT_MASK(42)/DMA_BIT_MASK(32) \/* NEG: 32 bit mask *\//,NEG: 32 bit mask,pos)

# the H2T slots are not handed to the host before the first command
sim-mutation-chnoinit:
	$(call mutant,chnoinit,s/e\[0\] = 1;/e[0] = 0; \/* NEG: slots left firmware owned *\//,NEG: slots left firmware owned,pos)

# READY is never written to SCRATCH3
sim-mutation-chnos3:
	$(call mutant,chnos3,s/ane_h18_scratch_write(ane, 3, ANE_H18_HS_READY);/(void)0; \/* NEG: no SCRATCH3 *\//,NEG: no SCRATCH3,pos)

# a ring outside the table surface is accepted
CHNOVALID_SED := s/ring - tb->iova >= tb->size || size \* ANE_H18_CH_SLOT > tb->size - (ring - tb->iova)/0 \/* NEG: ring bound off *\//
sim-mutation-chnovalid:
	$(call mutant,chnovalid,$(CHNOVALID_SED),NEG: ring bound off,pos)

# the ring bound is the old form that wraps past 2^64
CHNOWRAP_SED := s/ring - tb->iova >= tb->size || size \* ANE_H18_CH_SLOT > tb->size - (ring - tb->iova)/ring + size * ANE_H18_CH_SLOT > tb->iova + tb->size \/* NEG: wrapping bound *\//
sim-mutation-chnowrap:
	$(call mutant,chnowrap,$(CHNOWRAP_SED),NEG: wrapping bound,pos)

# a SCRATCH3 that stays READY is accepted
sim-mutation-chs3skip:
	$(call mutant,chs3skip,s/^\tif (s3)$$/\tif (0 \/* NEG: S3 not checked *\/)/,NEG: S3 not checked,pos)

# a failing acknowledgement is accepted
sim-mutation-chnoack:
	$(call mutant,chnoack,s/return ack ? -EREMOTEIO : 0;/return 0; \/* NEG: ack ignored *\//,NEG: ack ignored,pos)

# the doorbell is never rung
sim-mutation-chnobell:
	$(call mutant,chnobell,s/writel(BIT(io->bit), ane->doorbell);/(void)0; \/* NEG: no doorbell *\//,NEG: no doorbell,pos)

# a ring that overlaps the table entries or another ring is accepted
sim-mutation-chnoverlap:
	$(call mutant,chnoverlap,s/if (lo < table + (u64)ANE_H18_CH_COUNT \* ANE_H18_CH_ENTRY \&\& hi > table) {/if (0 \/* NEG: overlap check off *\/) {/,NEG: overlap check off,pos)

# the snapshot after SCRATCH3 is not taken
sim-mutation-chnosnap:
	$(call mutant,chnosnap,s/ane_h18_chan_snapshot(ane, \"after SCRATCH3\", true);/(void)0; \/* NEG: no snapshot *\//,NEG: no snapshot,pos)

# the snapshot prints all-zero lines of the firmware rings
sim-mutation-chsnapw:
	$(call mutant,chsnapw,s/if (!(a | b))/if (0 \/* NEG: zero lines printed *\/)/,NEG: zero lines printed,pos)

# the SHAREDMALLOC ring is never served
sim-mutation-chnoserve:
	$(call mutant,chnoserve,s/if (!ane->mal_ring)/if (1 \/* NEG: ring not served *\/)/,NEG: ring not served,pos)

# a firmware FREE is not answered
sim-mutation-chnofreeans:
	$(call mutant,chnofreeans,s/WRITE_ONCE(slot\[0\], 1);/(void)0; \/* NEG: FREE not answered *\//,NEG: FREE not answered,pos)

# a pending IPI is never acknowledged
sim-mutation-chnoipiack:
	$(call mutant,chnoipiack,s/writel(pend, ane->ipi_ack);/(void)0; \/* NEG: no ack *\//,NEG: no ack,pos)

# the terminal ring text is not printed
sim-mutation-chnotext:
	$(call mutant,chnotext,s/if (any \&\& shown++ < 32)/if (0 \/* NEG: no terminal text *\/)/,NEG: no terminal text,pos)

# the program file is accepted without its checks
sim-mutation-pgnoparse:
	$(call mutant,pgnoparse,s/ret = ane_h18_prog_parse/ret = 0 \&\& \/* NEG: parse skipped *\/ ane_h18_prog_parse/,NEG: parse skipped,pos)

# a section may run past the end of the file
sim-mutation-pgnobounds:
	$(call mutant,pgnobounds,s/ size > n - off/ 0 \/* NEG: no section end check *\//,NEG: no section end check,pos)

# hs_prog without hs_start is not refused
sim-mutation-pgnostartgate:
	$(call mutant,pgnostartgate,s/ || (hs_prog \&\& !hs_start)/ \/* NEG: no hs_start gate for hs_prog *\//,NEG: no hs_start gate for hs_prog,pos)

# the command block stays 0x100 bytes with hs_prog
sim-mutation-pgblock:
	$(call mutant,pgblock,s/hs_prog ? ANE_H18_PROG_BLOCK : ANE_H18_CMD_BLOCK/ANE_H18_CMD_BLOCK \/* NEG: small block *\//,NEG: small block,pos)

# the call cookie is not at +0x20
sim-mutation-pgcookie:
	$(call mutant,pgcookie,s/memcpy(cmd + 0x20, \&cookie, 8);/memcpy(cmd + 0x28, \&cookie, 8); \/* NEG: cookie at +0x28 *\//,NEG: cookie at +0x28,pos)

# the IOVA of a section or buffer is not at +0x18 of its record
sim-mutation-pgiovaoff:
	$(call mutant,pgiovaoff,s/memcpy(r + 0x18, \&iova, 8);/memcpy(r + 0x10, \&iova, 8); \/* NEG: iova at +0x10 *\//,NEG: iova at +0x10,pos)

# a section record sits at the slot of its index, not of its id
sim-mutation-pgslot:
	$(call mutant,pgslot,s/(size_t)(p->sec\[i\].id - 1) \* 0x30/(size_t)i * 0x30 \/* NEG: slot = index *\//,NEG: slot = index,pos)

# every buffer is announced as an input
sim-mutation-pgouttype:
	$(call mutant,pgouttype,s/type = p->io\[i\].dir == 1 ? 1 : 0;/type = 0; \/* NEG: every buffer is type 0 *\//,NEG: every buffer is type 0,pos)

# the section bytes are not copied into their surfaces
sim-mutation-pgnosecdata:
	$(call mutant,pgnosecdata,s/memcpy(b->va, fw + p->sec\[i\].off, p->sec\[i\].size);/(void)fw; \/* NEG: no section bytes *\//,NEG: no section bytes,pos)

# the input data of the file is not copied into its buffers
sim-mutation-pgnoindata:
	$(call mutant,pgnoindata,s/memcpy(b->va, fw + p->io\[i\].doff, p->io\[i\].dsize);/(void)fw; \/* NEG: no input data *\//,NEG: no input data,pos)

# the call latency stamp is the start of the call, not the moment the finish event was seen (the stamp moved into WRITE_ONCE with #779)
sim-mutation-pgnostamp:
	$(call mutant,pgnostamp,s/WRITE_ONCE(ane->call_t1, ktime_get_ns());/WRITE_ONCE(ane->call_t1, ane->call_t0); \/* NEG: stamp is the start *\//,NEG: stamp is the start,pos)

# prog_out_words logs no output buffer
sim-mutation-pgnooutdump:
	$(call mutant,pgnooutdump,s/if (prog_out_words && p->io\[i\].dir == 1)/if (0) \/* NEG: no output dump *\//,NEG: no output dump,pos)

# hs_prog_calls sends one call whatever its value
sim-mutation-pgonecall:
	$(call mutant,pgonecall,s/for (pass = 1; pass <= calls; pass++)/for (pass = 1; pass <= 1; pass++) \/* NEG: one call *\//,NEG: one call,pos)

# an IO_T2H slot is not given back
sim-mutation-pgnogiveback:
	$(call mutant,pgnogiveback,s/WRITE_ONCE(slot\[0\], hdr | 1);/(void)hdr; \/* NEG: T2H slot not given back *\//,NEG: T2H slot not given back,pos)

# the IO_T2H doorbell is not rung
sim-mutation-pgnodoorbell:
	$(call mutant,pgnodoorbell,s/writel(BIT(r->bit), ane->doorbell);/(void)r; \/* NEG: no T2H doorbell *\//,NEG: no T2H doorbell,pos)

# an unload command the firmware never answers is followed by the power cycle of the domain
sim-mutation-pgunloadtimeout:
	$(call mutant,pgunloadtimeout,s/^[[:space:]]*ane_h18_failpath_recover(ane);/(void)0; \/* NEG: no recovery after an unanswered unload *\//,NEG: no recovery after an unanswered unload,pos)

# a never written IO_T2H slot counts as an event
sim-mutation-pgemptyslot:
	$(call mutant,pgemptyslot,s/if ((hdr \& 1) || !hdr)/if (hdr \& 1 \/* NEG: empty slot is an event *\/)/,NEG: empty slot is an event,pos)

# a slot with a length and no address yet counts as published
sim-mutation-pgearlylen:
	$(call mutant,pgearlylen,s/ || !hdr/ || \/* NEG: length counts as published *\/ !(hdr | READ_ONCE(slot[1]))/,NEG: length counts as published,pos)

# no DART exception dump after the call
sim-mutation-pgnodartpost:
	$(call mutant,pgnodartpost,s/ane_h18_dart_exc(ane, \"after the call\");/(void)0; \/* NEG: no DART dump after the call *\//,NEG: no DART dump after the call,pos)

# the DART dump prints more than eight stream records
sim-mutation-pgdartcap:
	$(call mutant,pgdartcap,s/shown < ANE_H18_DART_EXC_SIDS; bit++/shown < ANE_H18_DART_EXC_SIDS + 8; bit++ \/* NEG: no cap *\//,NEG: no cap,pos)

# PREMAP_BUFFER is never sent
sim-mutation-pgnopremap:
	$(call mutant,pgnopremap,s/if (hs_premap) {/if (0 \/* NEG: no premap *\/) {/,NEG: no premap,pos)

# the PREMAP_BUFFER type is not at +0x10
sim-mutation-pgpremaptype:
	$(call mutant,pgpremaptype,s/memcpy(cmd + 0x10, \&type, 4);/memcpy(cmd + 0x14, \&type, 4); \/* NEG: type at +0x14 *\//,NEG: type at +0x14,pos)

# the DART instances 1 to 3 are not read
sim-mutation-pgnodartinst:
	$(call mutant,pgnodartinst,s/if (dart_inst \& BIT(k))/if (0 \/* NEG: no instance dump *\/)/,NEG: no instance dump,pos)

# the stream records of an instance are read four bytes off
sim-mutation-pgdartrec:
	$(call mutant,pgdartrec,s/0x8000 + 0x40 \* sids\[i\] + rec\[j\]/0x8000 + 0x40 * sids[i] + rec[j] + 4 \/* NEG: records at +4 *\//,NEG: records at +4,pos)

# a malformed PREMAP_BUFFER answer counts as a refusal
sim-mutation-pgpremapmal:
	$(call mutant,pgpremapmal,s/return -EPROTO;\t\/\* not the answer to this command \*\//return -EREMOTEIO;/,return -EREMOTEIO;,pos)

# a mask bit above instance 3 is accepted
sim-mutation-pgnomaskcheck:
	$(call mutant,pgnomaskcheck,s/ || (dart_inst \& ~(BIT(ANE_H18_DART_INSTANCES) - 1))/ \/* NEG: no mask check *\//,NEG: no mask check,pos)

# a change snapshot prints as many lines as an explicit one
sim-mutation-chsnaplim:
	$(call mutant,chsnaplim,s/(full ? 24 : 4)/24 \/* NEG: no change cap *\//,NEG: no change cap,pos)

# a change snapshot prints the terminal text
sim-mutation-chsnaptxt:
	$(call mutant,chsnaptxt,s/rings\[i\].type == 2 \&\& full/rings[i].type == 2 \&\& 1 \/* NEG: no full flag *\//,NEG: no full flag,pos)

# change snapshots are not capped per wait
sim-mutation-chnocap:
	$(call mutant,chnocap,s/if (ane->snap_left) {/if (1 \/* NEG: no cap *\/) {/,NEG: no cap,pos)

# the ack is written even when nothing is pending
sim-mutation-chackalways:
	$(call mutant,chackalways,s/	if (pend) {/	if (1 \/* NEG: ack always *\/) {/,NEG: ack always,pos)

# START and RESOURCE_INFO_GET are sent without hs_start
sim-mutation-chnostartgate:
	$(call mutant,chnostartgate,s/if (seq\[i\].start_only \&\& !hs_start)/if (0 \/* NEG: start commands always *\/)/,NEG: start commands always,pos)

# the resident call timeout watchdog (goal G05, issue #1085): each control breaks one duty and the
# WD checks, or the resident-spec check CI runs, must fail. The last one adds a module-global quarantine
# flag and runs the dual-engine check alone (mode pos-dual-engine): DE2 must then fail, since ANE1's open
# would be refused for ANE0's wedge.
sim-mutation-wdnoarm:
	$(call mutant,wdnoarm,s/ane_h18_res_watchdog_arm_unload(ane$(COMMA) slot$(COMMA) t_ret$(COMMA) d_ret);/\/* NEG: the watchdog is never armed *\//,NEG: the watchdog is never armed,pos)

sim-mutation-wdnoarm-spec:
	$(call mutant,wdnoarm-spec,s/ane_h18_res_watchdog_arm_unload(ane$(COMMA) slot$(COMMA) t_ret$(COMMA) d_ret);/\/* NEG: the watchdog is never armed *\//,NEG: the watchdog is never armed,resident-spec)

sim-mutation-wdnoring:
	$(call mutant,wdnoring,s/writel(BIT(ane->io_ring.bit)$(COMMA) ane->doorbell);/\/* NEG: the watchdog never rings *\//,NEG: the watchdog never rings,pos)

sim-mutation-wdnorecover:
	$(call mutant,wdnorecover,/^static void ane_h18_res_watchdog_recovered/$(COMMA)/^}/s/ane->live_broken = false;/ane->live_broken = true; \/* NEG: a recovered engine stays broken *\//,NEG: a recovered engine stays broken,pos)

sim-mutation-wdnocancel:
	$(call mutant,wdnocancel,s/cancel_delayed_work_sync(&ane->res_watchdog);/\/* NEG: the watchdog outlives remove *\//,NEG: the watchdog outlives remove,pos)

sim-mutation-wdnorearm:
	$(call mutant,wdnorearm,s/ane_h18_res_watchdog_rearm(ane);/\/* NEG: a refused open arms nothing *\//,NEG: a refused open arms nothing,pos)

sim-mutation-wdrefusalbroken:
	$(call mutant,wdrefusalbroken,s/ane->live_broken = false;/ane->live_broken = ane->live_broken; \/* NEG: a refusal keeps the engine broken *\//,NEG: a refusal keeps the engine broken,pos)

sim-mutation-wdnoserve:
	$(call mutant,wdnoserve,/^static bool ane_h18_res_watchdog_serve/$(COMMA)/^}/s/ane_h18_chan_poll(ane$(COMMA) 1$(COMMA) &digest$(COMMA) &last_pend);/\/* NEG: the tick serves nothing *\//,NEG: the tick serves nothing,pos)

sim-mutation-wdnodrain:
	$(call mutant,wdnodrain,/^static bool ane_h18_res_watchdog_serve/$(COMMA)/^}/s/ane_h18_prog_t2h(ane$(COMMA) &ane->t2h_cursor$(COMMA) &fin);/\/* NEG: the tick drains nothing *\//,NEG: the tick drains nothing,pos)

sim-mutation-wdnosettle:
	$(call mutant,wdnosettle,s/if (ane->res_watchdog_settle) {/if (0) { \/* NEG: the settle window never runs *\//,NEG: the settle window never runs,pos)

sim-mutation-resnofreemal:
	$(call mutant,resnofreemal,s/ane_h18_mal_reset(ane);/\/* NEG: the reset keeps the dead firmware MALLOC blocks *\//,NEG: the reset keeps the dead firmware MALLOC blocks,pos)

sim-mutation-wdglobalbroken:
sim-mutation-wdglobalbroken:
	$(call mutant,wdglobalbroken,s/^static void ane_h18_res_watchdog_work(struct work_struct \*work);/static bool ane_h18_neg_broken_any; \/* NEG: a quarantine anywhere refuses every open *\/\nstatic void ane_h18_res_watchdog_work(struct work_struct *work);/;s/if (!ane->live || ane->live_broken) {/if (!ane->live || ane->live_broken || ane_h18_neg_broken_any) {/;s/ane->res_watchdog_rings = 0;/ane->res_watchdog_rings = 0; ane_h18_neg_broken_any = true;/,NEG: a quarantine anywhere refuses every open,pos-dual-engine)

# prog_kern_slot is ignored when building LOAD_PROGRAM slot 1
sim-mutation-pgkernslot:
	$(call mutant,pgkernslot,s/bool use_kern = prog_kern_slot/bool use_kern = false \&\& prog_kern_slot \/* NEG: kern slot off *\//,NEG: kern slot off,pos)

# LOAD_PROGRAM slot 1 forgets to subtract the 0x4000 const header when using pg_kern
sim-mutation-pgkernsize:
	$(call mutant,pgkernsize,s/p->sec\[i\].size - 0x4000/p->sec[i].size \/* NEG: full sec2 size *\//,NEG: full sec2 size,pos)

# prog_kern_slot=1 without hs_prog or prog_iova_kern is not refused
sim-mutation-pgkernslotgate:
	$(call mutant,pgkernslotgate,s/if (prog_kern_slot \&\& (!hs_prog || !prog_iova_kern)) {/if (0 \/* NEG: kern slot gate off *\/) {/,NEG: kern slot gate off,pos)

# fixed-IOVA overlap against LIVE/HELD resident slots is skipped
sim-mutation-resnooverlap:
	$(call mutant,resnooverlap,s/ret = ane_h18_res_check_overlap(\&ane->res_tab$(COMMA) ranges$(COMMA) nranges);/ret = 0; \/* NEG: overlap check off *\//,NEG: overlap check off,pos)

# stale-generation handle check is skipped on slot reuse
sim-mutation-resnogen:
	$(call mutant_progtab,resnogen,s/if (slot->state == ANE_H18_SLOT_FREE || slot->handle != handle || slot->gen != gen)/if (slot->state == ANE_H18_SLOT_FREE \/* NEG: gen check off *\/)/,NEG: gen check off,pos)

# failed firmware unload frees resident surfaces instead of holding them
sim-mutation-resfreeonfail:
	$(call mutant,resfreeonfail,s/if (unload_err) {/if (0 \/* NEG: free on unload fail *\/) {/,NEG: free on unload fail,pos)

# second concurrent open on resident debugfs session is allowed
sim-mutation-resnoexcl:
	$(call mutant,resnoexcl,s/else if (ane->res_open)/else if (0 \/* NEG: exclusive open off *\/)/,NEG: exclusive open off,pos)

# finish event matching ignores prog_id/proc_id on resident calls (the single-call match gained the callm guard with #825)
sim-mutation-resnomatchid:
	$(call mutant,resnomatchid,s/ane->call_match_ids && !ane->call_nids/0 \&\& !ane->call_nids \/* NEG: prog+proc match off *\//,NEG: prog+proc match off,pos)

# resident DESTROY_PROGRAM sends 0x10/8 bytes instead of proven 0x0c/4 bytes
sim-mutation-resdestroylen:
	$(call mutant,resdestroylen,s/ANE_H18_CSNE_DESTROY_PROGRAM$(COMMA) 0x0c$(COMMA) false$(COMMA) 0$(COMMA) cmd + 8$(COMMA) 4/ANE_H18_CSNE_DESTROY_PROGRAM$(COMMA) 0x10$(COMMA) false$(COMMA) 0$(COMMA) cmd + 8$(COMMA) 8 \/* NEG: destroy len 0x10 *\//,NEG: destroy len 0x10,pos)

# duplicate LIVE prog_id from LOAD_PROGRAM is accepted without quarantining
sim-mutation-resnodupprog:
	$(call mutant,resnodupprog,s/ || ane_h18_res_has_prog_id(\&ane->res_tab$(COMMA) prog)/ \/* NEG: dup prog_id allowed *\//,NEG: dup prog_id allowed,pos)

# short unmap during partial-map rollback frees pages instead of keeping them leaked/HELD
sim-mutation-resrollshort:
	$(call mutant,resrollshort,s/if (un != off) {/if (0 \/* NEG: short rollback ignored *\/) {/,NEG: short rollback ignored,pos)

# CALL_IO / CALL_MULTI_IO skips zeroing the writable input tail [in_len .. surface.size)
sim-mutation-resionotailzero:
	$(call mutant,resionotailzero,s/if (io->in_len\[j\] < p->io\[idx\].size)/if (0 \/* NEG: input tail not zeroed *\/)/,NEG: input tail not zeroed,pos)

# CALL_IO / CALL_MULTI_IO skips bounding in_len against ANEP-mapped surface sizes
sim-mutation-resionobounds:
	$(call mutant,resionobounds,s/mreq->inputs\[j\].len > p->io\[found\].size/0 \/* NEG: ioctl len bounds off *\//,NEG: ioctl len bounds off,pos)

# CALL_IO skips ABI version/flags/reserved validation
sim-mutation-resionoverflag:
	$(call mutant,resionoverflag,s/sreq.version != ANE_H18_RES_ABI_VERSION || sreq.flags || sreq.reserved/0 \/* NEG: abi ver\/flags off *\//,NEG: abi ver/flags off,pos)

# CALL_IO / CALL_MULTI_IO ignores surface direction (dir==0 vs dir==1) when resolving surface IDs
sim-mutation-resionodir:
	$(call mutant,resionodir,s/p->io\[i\].dir == 1 && p->io\[i\].id == mreq->outputs\[j\].surface_id/p->io[i].id == mreq->outputs[j].surface_id \/* NEG: out dir off *\//,NEG: out dir off,pos)

# CALL_IO / CALL_MULTI_IO copies output back to userspace even after a failed firmware call
sim-mutation-resiocopyonerr:
	$(call mutant,resiocopyonerr,/&io$(COMMA) 1$(COMMA) &ns$(COMMA) &digest/$(COMMA)/^out_free:/ s/^\tif (!ret) {/\tif (!ret || out_bufs[0] \/* NEG: copy on err *\/) {/,NEG: copy on err,pos)

# CALL_IO / CALL_MULTI_IO allows overwriting an embedded-input control surface (nonzero doff or dsize)
sim-mutation-resioembed:
	$(call mutant,resioembed,s/p->io\[found\].doff || p->io\[found\].dsize/0 \/* NEG: embedded input allowed *\//,NEG: embedded input allowed,pos)

# retain holds res_lock across request_firmware (it allocates and can block until the fallback timeout)
sim-mutation-resfwlock:
	$(call mutant,resfwlock,s/if (request_firmware(\&blob$(COMMA) fw_name$(COMMA) ane->dev))/if (mutex_lock(\&ane->res_lock)$(COMMA) ret = request_firmware(\&blob$(COMMA) fw_name$(COMMA) ane->dev)$(COMMA) mutex_unlock(\&ane->res_lock)$(COMMA) ret) \/* NEG: fw under lock *\//,NEG: fw under lock,pos)

# the debugfs reply is copied to userspace with res_lock held
sim-mutation-resreadlock:
	$(call mutant,resreadlock,s/return simple_read_from_buffer(ubuf$(COMMA) count$(COMMA) ppos$(COMMA) reply$(COMMA) len);/mutex_lock(\&ane->res_lock); len = simple_read_from_buffer(ubuf$(COMMA) count$(COMMA) ppos$(COMMA) reply$(COMMA) len); mutex_unlock(\&ane->res_lock); return len; \/* NEG: read under lock *\//,NEG: read under lock,pos)

.PHONY: sim-mutation-resfwlock sim-mutation-resreadlock

# T8152 PMC floor is never raised before ANE work
sim-mutation-pmcnoraise:
	$(call mutant,pmcnoraise,s/ane_h18_pmc_raise_locked(ane->dev);/(void)ane; \/* NEG: pmc raise skipped *\//,NEG: pmc raise skipped,pos)

# T8152 PMC floor is never returned to 0 when idle
sim-mutation-pmcnodrop:
	$(call mutant,pmcnodrop,s/writel(cur \& ~ANE_H18_PMC_FLOOR_MASK, p->voters + ANE_H18_PMC_AGENT1_OFF);/(void)cur; \/* NEG: pmc drop skipped *\//,NEG: pmc drop skipped,pos)

# pmc_floor=1 on non-t8152 is not refused
sim-mutation-pmcnogate:
	$(call mutant,pmcnogate,s/if (pmc_floor == 1 && (!soc_sel->pmc_voters_pa || !soc_sel->pmc_rails_pa)) {/if (0 \/* NEG: non-t8152 pmc gate off *\/) {/,NEG: non-t8152 pmc gate off,neg-args)

sim-all: sim-test sim-matvec-check sim-positive-reads sim-negative-reads sim-dt-pmp sim-dt-lifecycle sim-dt-boot-profile sim-dt-align-check sim-negative-psd-never sim-negative-psd-wrong sim-negative-dt sim-negative-args sim-negative-boot \
	sim-mutation-nopwrstateid sim-mutation-novotecheck sim-mutation-nopdattach sim-mutation-noconfirm sim-mutation-nowindow sim-mutation-noundo sim-mutation-noack sim-mutation-nogate \
	sim-mutation-noconfirmboot sim-mutation-nopreflight sim-mutation-nohalt sim-mutation-nodomaingate sim-mutation-nosnapguard \
	sim-mutation-nocredit sim-mutation-wronghalf sim-mutation-nover sim-mutation-dartgate sim-mutation-hellogate \
	sim-mutation-mapgate sim-mutation-nofail sim-mutation-noundomap sim-mutation-norpmput \
	sim-mutation-nostop sim-mutation-noackstate \
	sim-mutation-nostate6 \
	sim-mutation-noshutfail \
	sim-mutation-noqueue \
	sim-mutation-hsnowake \
	sim-mutation-hsnohigh \
	sim-mutation-hsnofree \
	sim-mutation-hsunmapfirst \
	sim-mutation-hsnoiovaoverflow \
	sim-mutation-hsownedprogrefuse \
	sim-mutation-hsnoaliasunmap \
	sim-mutation-hsnodmawindrop \
	sim-mutation-hsnoaliasrollback \
	sim-mutation-hsbys7 \
	sim-mutation-hsnoreqgate \
	sim-mutation-retainmemnocap \
	sim-mutation-hsnolimit \
	sim-mutation-hsowndom \
	sim-mutation-hsmask \
	sim-mutation-chnoinit \
	sim-mutation-chnos3 \
	sim-mutation-chnovalid \
	sim-mutation-chs3skip \
	sim-mutation-chnoack \
	sim-mutation-chnobell \
	sim-mutation-chnoverlap \
	sim-mutation-chnowrap \
	sim-mutation-chnosnap \
	sim-mutation-chsnaplim \
	sim-mutation-wdnoarm \
	sim-mutation-wdnoarm-spec \
	sim-mutation-wdnoring \
	sim-mutation-wdnorecover \
	sim-mutation-wdnocancel \
	sim-mutation-wdnorearm \
	sim-mutation-wdrefusalbroken \
	sim-mutation-wdglobalbroken \
	sim-mutation-wdnoserve \
	sim-mutation-wdnodrain \
	sim-mutation-wdnosettle \
	sim-mutation-resnofreemal \
	sim-mutation-pgnopremap \
	sim-mutation-pgpremapmal \
	sim-mutation-pgpremaptype \
	sim-mutation-pgnodartinst \
	sim-mutation-pgdartrec \
	sim-mutation-pgnomaskcheck \
	sim-mutation-pgnodartpost \
	sim-mutation-pgdartcap \
	sim-mutation-pgnoparse \
	sim-mutation-pgnobounds \
	sim-mutation-pgnostartgate \
	sim-mutation-pgblock \
	sim-mutation-pgcookie \
	sim-mutation-pgiovaoff \
	sim-mutation-pgslot \
	sim-mutation-pgouttype \
	sim-mutation-pgnosecdata \
	sim-mutation-pgnoindata \
	sim-mutation-pgnogiveback \
	sim-mutation-pgnodoorbell \
	sim-mutation-pgunloadtimeout \
	sim-mutation-pgemptyslot \
	sim-mutation-pgnostamp \
	sim-mutation-pgnooutdump \
	sim-mutation-pgonecall \
	sim-mutation-pgearlylen \
	sim-mutation-pgkernslot \
	sim-mutation-pgkernsize \
	sim-mutation-pgkernslotgate \
	sim-mutation-resnooverlap \
	sim-mutation-resnogen \
	sim-mutation-resfreeonfail \
	sim-mutation-resnoexcl \
	sim-mutation-resnomatchid \
	sim-mutation-resdestroylen \
	sim-mutation-resnodupprog \
	sim-mutation-resrollshort \
	sim-mutation-resionotailzero \
	sim-mutation-resionobounds \
	sim-mutation-resionoverflag \
	sim-mutation-resionodir \
	sim-mutation-resiocopyonerr \
	sim-mutation-resioembed \
	sim-mutation-resfwlock \
	sim-mutation-resreadlock \
	sim-mutation-pmcnoraise \
	sim-mutation-pmcnodrop \
	sim-mutation-pmcnogate \
	sim-mutation-chsnaptxt \
	sim-mutation-chsnapw \
	sim-mutation-chnoserve \
	sim-mutation-chnofreeans \
	sim-mutation-chnoipiack \
	sim-mutation-chnotext \
	sim-mutation-chnocap \
	sim-mutation-chackalways \
	sim-mutation-chnostartgate

clean:
	$(MAKE) -C $(KERNELDIR) M=$(PWD) clean
	rm -f sim/sim_h18 sim/sim_dt_pmp sim/sim_dt_lifecycle

.PHONY: sim-mutation-retainmemnocap sim-matvec-check sim-dt-pmp sim-dt-lifecycle sim-positive-reads sim-positive-reads-single sim-negative-reads sim-mutation-nopwrstateid sim-mutation-novotecheck sim-mutation-nopdattach sim-mutation-pgpremapmal sim-mutation-pgnopremap sim-mutation-pgpremaptype sim-mutation-pgnodartinst sim-mutation-pgdartrec sim-mutation-pgnomaskcheck sim-mutation-pgnodartpost sim-mutation-pgdartcap sim-mutation-pgearlylen sim-mutation-pgkernslot sim-mutation-pgkernsize sim-mutation-pgkernslotgate sim-mutation-resnooverlap sim-mutation-resnogen sim-mutation-resfreeonfail sim-mutation-resnoexcl sim-mutation-resnomatchid sim-mutation-resdestroylen sim-mutation-resnodupprog sim-mutation-resrollshort sim-mutation-resionotailzero sim-mutation-resionobounds sim-mutation-resionoverflag sim-mutation-resionodir sim-mutation-resiocopyonerr sim-mutation-resioembed sim-mutation-pmcnoraise sim-mutation-pmcnodrop sim-mutation-pmcnogate sim-mutation-pgnoparse sim-mutation-pgnobounds sim-mutation-pgnostartgate sim-mutation-pgblock sim-mutation-pgcookie sim-mutation-pgiovaoff sim-mutation-pgslot sim-mutation-pgouttype sim-mutation-pgnosecdata sim-mutation-pgnoindata sim-mutation-pgnogiveback sim-mutation-pgnostamp sim-mutation-pgnooutdump sim-mutation-pgonecall sim-mutation-pgnodoorbell sim-mutation-pgunloadtimeout sim-mutation-pgemptyslot sim-mutation-chsnaplim sim-mutation-chsnaptxt sim-mutation-chnostartgate sim-mutation-chnocap sim-mutation-chackalways sim-mutation-chnotext sim-mutation-chnoserve sim-mutation-chnofreeans sim-mutation-chnoipiack sim-mutation-chnosnap sim-mutation-chsnapw sim-mutation-chnowrap sim-mutation-chnoverlap sim-mutation-chnoinit sim-mutation-chnos3 sim-mutation-chnovalid sim-mutation-chs3skip sim-mutation-chnoack sim-mutation-chnobell sim-mutation-hsnowake sim-mutation-hsnohigh sim-mutation-hsnofree sim-mutation-hsbys7 sim-mutation-hsnoreqgate sim-mutation-hsnolimit sim-mutation-hsowndom sim-mutation-hsmask sim-mutation-noqueue sim-mutation-noshutfail sim-mutation-nostate6 sim-mutation-nostop sim-mutation-noackstate sim-mutation-mapgate sim-mutation-nofail sim-mutation-noundomap sim-mutation-norpmput sim-mutation-nocredit sim-mutation-wronghalf sim-mutation-nover sim-mutation-dartgate sim-mutation-hellogate sim-negative-boot sim-mutation-noconfirmboot sim-mutation-nopreflight sim-mutation-nohalt default modules sim-test sim-negative-psd-never sim-negative-psd-wrong sim-negative-dt sim-negative-args \
	sim-mutation-noconfirm sim-mutation-nowindow sim-mutation-noundo sim-mutation-noack sim-mutation-nogate sim-mutation-nodomaingate sim-mutation-nosnapguard sim-mutation-wdnoarm sim-mutation-wdnoarm-spec sim-mutation-wdnoring sim-mutation-wdnorecover sim-mutation-wdnocancel sim-mutation-wdnorearm sim-mutation-wdrefusalbroken sim-mutation-wdglobalbroken sim-mutation-wdnoserve sim-mutation-wdnodrain sim-mutation-wdnosettle sim-dt-align-check sim-all clean
endif
