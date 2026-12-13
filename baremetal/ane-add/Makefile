# BMN-04: build the ane-add payload for the T8103 KIS RAM-chainload path.
#
#   make            -> ane-add-payload.bin (flat image, LOAD_ADDR entry)
#   make check      -> host-side checks (no hardware)
#
# Knobs:
#   LOAD_ADDR  physical address the chainloader drops the image at.
#              Default sits ~512 MiB into DRAM on a 16 GiB T8103.
#   UART_BASE  s5l debug uart. 0x235200000 is the j274 console uart;
#              try 0x235204000 / 0x235208000 if the run is silent.
#   ANEC       fixture to embed (default: the h13-anec add program).

AARCH64		?= aarch64-linux-gnu
CC		:= $(AARCH64)-gcc
OBJCOPY		:= $(AARCH64)-objcopy
LD		:= $(AARCH64)-ld

LOAD_ADDR	?= 0x8100000000
UART_BASE	?= 0x235200000
ANEC		?= ../../fixtures/h13-anec/add/program-0.anec

CFLAGS		:= -ffreestanding -nostdlib -fno-builtin -fno-stack-protector \
		   -fno-pic -fno-pie -O2 -Wall -Wextra -mgeneral-regs-only \
		   -DUART_BASE=$(UART_BASE)UL -I.
ASFLAGS		:= -DANEC_PATH='"$(ANEC)"'

OBJS		:= start.o payload.o

all: ane-add-payload.bin

ane-add-payload.elf: link.ld $(OBJS)
	$(LD) --defsym LOAD_ADDR=$(LOAD_ADDR) -T link.ld -o $@ $(OBJS)

ane-add-payload.bin: ane-add-payload.elf
	$(OBJCOPY) -O binary $< $@

start.o: start.S
	$(CC) $(CFLAGS) $(ASFLAGS) -c -o $@ $<

payload.o: payload.c regs.h ane_add.h ane_add_io.h
	$(CC) $(CFLAGS) -c -o $@ $<

HOSTCC	?= cc
HOST_BINS := test_ane_add test_ane_add_geofail

test_ane_add: test_ane_add.c ane_add.h ane_add_io.h regs.h anec_blob.o
	$(HOSTCC) -O0 -Wall -Wextra -I. -o $@ test_ane_add.c anec_blob.o

test_ane_add_geofail: test_ane_add.c ane_add.h ane_add_io.h regs.h anec_blob_geofail.o
	$(HOSTCC) -O0 -Wall -Wextra -DGEOFAIL -I. -o $@ test_ane_add.c anec_blob_geofail.o

anec_blob.o: anec_blob.S
	$(HOSTCC) -c -DANEC_PATH='"$(CURDIR)/../../fixtures/h13-anec/add/program-0.anec"' -o $@ $<

geofail_blob.bin: ../../fixtures/h13-anec/add/program-0.anec
	head -c 100 $< > $@

anec_blob_geofail.o: anec_blob.S geofail_blob.bin
	$(HOSTCC) -c -DANEC_PATH='"$(CURDIR)/geofail_blob.bin"' -o $@ $<

host-test: $(HOST_BINS)
	./test_ane_add
	./test_ane_add_geofail

check:
	python3 check_payload.py

clean:
	rm -f ane-add-payload.elf ane-add-payload.bin $(OBJS) $(HOST_BINS) \
		anec_blob.o anec_blob_geofail.o geofail_blob.bin

.PHONY: all check host-test clean
