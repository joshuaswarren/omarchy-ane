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

clean:
	rm -f $(OBJS) ane-t8152-payload.elf ane-t8152-payload.bin ane-t8152-payload.map

.PHONY: all check clean
