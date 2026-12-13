# ane-t8152 payload: BMN first step rungs 0-3 for the M6 ANE0.
# Builds a flat binary for the KIS chainload / aura stage-2 kernel record.

CROSS   ?= aarch64-linux-gnu-
CC      := $(CROSS)gcc
OBJCOPY := $(CROSS)objcopy
NM      := $(CROSS)nm

LOAD_ADDR ?= 0x830000000
UART_BASE ?= 0

CFLAGS  := -Os -ffreestanding -fno-builtin -fno-stack-protector \
           -nostdlib -Wall -Wextra \
           -DUART_BASE=$(UART_BASE)ULL
LDFLAGS := -nostdlib -T link.ld -Wl,--defsym,LOAD_ADDR=$(LOAD_ADDR) \
           -Wl,-Map=ane-t8152-payload.map

OBJS := start.o payload.o prog.o

all: ane-t8152-payload.bin

ane-t8152-payload.elf: $(OBJS) link.ld
	$(CC) $(CFLAGS) $(OBJS) -o $@ $(LDFLAGS)

ane-t8152-payload.bin: ane-t8152-payload.elf
	$(OBJCOPY) -O binary $< $@

check: ane-t8152-payload.elf
	python3 check_payload.py ane-t8152-payload.elf

payload.o: regs.h dart_tunables.h dart_tables.h adt.h rung0_fdt.h reg_step.h \
           rung3_dart.h rung4_rtkit.h rung5_handshake.h rtk_step.h surf_tables.h \
           mal_step.h prog_parse.h hs_chan.h io_rings.h rung6_prog.h payload_main.h

HOSTCC ?= cc
HOST_BINS = test_adt_walk test_dart_tables test_pg_parse test_surf_tables \
	test_mal_step test_io_rings test_reg_step test_rung6_prog \
	test_rtk_step test_hs_chan test_rung0_fdt test_rung3_dart test_rung4_rtkit test_rung5_handshake test_payload_main
test_adt_walk: test_adt_walk.c adt.h
	$(HOSTCC) -O0 -Wall -Wextra -o $@ test_adt_walk.c

test_dart_tables: test_dart_tables.c dart_tables.h regs.h
	$(HOSTCC) -O0 -Wall -Wextra -o $@ test_dart_tables.c

test_pg_parse: test_pg_parse.c prog_parse.h regs.h
	$(HOSTCC) -O0 -Wall -Wextra -o $@ test_pg_parse.c

test_surf_tables: test_surf_tables.c surf_tables.h regs.h
	$(HOSTCC) -O0 -Wall -Wextra -o $@ test_surf_tables.c

test_mal_step: test_mal_step.c mal_step.h surf_tables.h regs.h
	$(HOSTCC) -O0 -Wall -Wextra -o $@ test_mal_step.c

test_io_rings: test_io_rings.c io_rings.h surf_tables.h regs.h
	$(HOSTCC) -O0 -Wall -Wextra -o $@ test_io_rings.c

test_reg_step: test_reg_step.c reg_step.h regs.h
	$(HOSTCC) -O0 -Wall -Wextra -o $@ test_reg_step.c

test_rung6_prog: test_rung6_prog.c rung6_prog.h io_rings.h surf_tables.h prog_parse.h dart_tables.h reg_step.h dart_tunables.h regs.h
	$(HOSTCC) -O0 -Wall -Wextra -o $@ test_rung6_prog.c

test_rtk_step: test_rtk_step.c rtk_step.h regs.h
	$(HOSTCC) -O0 -Wall -Wextra -o $@ test_rtk_step.c

test_hs_chan: test_hs_chan.c hs_chan.h surf_tables.h mal_step.h prog_parse.h regs.h
	$(HOSTCC) -O0 -Wall -Wextra -o $@ test_hs_chan.c

test_rung0_fdt: test_rung0_fdt.c rung0_fdt.h adt.h
	$(HOSTCC) -O0 -Wall -Wextra -o $@ test_rung0_fdt.c

test_rung3_dart: test_rung3_dart.c rung3_dart.h rung0_fdt.h adt.h dart_tables.h reg_step.h dart_tunables.h regs.h
	$(HOSTCC) -O0 -Wall -Wextra -o $@ test_rung3_dart.c

test_rung4_rtkit: test_rung4_rtkit.c rung4_rtkit.h rtk_step.h dart_tables.h reg_step.h dart_tunables.h regs.h
	$(HOSTCC) -O0 -Wall -Wextra -o $@ test_rung4_rtkit.c

test_rung5_handshake: test_rung5_handshake.c rung5_handshake.h hs_chan.h mal_step.h surf_tables.h rtk_step.h dart_tables.h reg_step.h dart_tunables.h prog_parse.h regs.h
	$(HOSTCC) -O0 -Wall -Wextra -o $@ test_rung5_handshake.c

test_payload_main: test_payload_main.c payload_main.h rung0_fdt.h adt.h dart_tunables.h dart_tables.h reg_step.h rung3_dart.h rtk_step.h rung4_rtkit.h surf_tables.h mal_step.h prog_parse.h hs_chan.h rung5_handshake.h io_rings.h rung6_prog.h regs.h
	$(HOSTCC) -O0 -Wall -Wextra -o $@ test_payload_main.c

host-test: $(HOST_BINS)
	./test_adt_walk
	./test_dart_tables
	./test_pg_parse
	./test_surf_tables
	./test_mal_step
	./test_io_rings
	./test_reg_step
	./test_rung6_prog
	./test_rtk_step
	./test_hs_chan
	./test_rung0_fdt
	./test_rung3_dart
	./test_rung4_rtkit
	./test_rung5_handshake
	./test_payload_main

clean:
	rm -f $(OBJS) ane-t8152-payload.elf ane-t8152-payload.bin $(HOST_BINS) ane-t8152-payload.map

.PHONY: all check host-test clean
