LIB_NAME = libane

ifeq ($(origin CC),default)
CC = gcc
endif
CFLAGS = -I. -Wall -Werror -Wextra \
	-Wdeclaration-after-statement \
	-O3 -fPIC -std=gnu99

LIBDRM_CFLAGS := $(shell pkg-config --cflags libdrm 2>/dev/null || echo -I/usr/include/libdrm)
LIBS = $(LIBDRM_CFLAGS) -I../ane/src/uapi/drm

BUILD_DIR = .
SRC_DIR = .

OBJECTS = $(BUILD_DIR)/ane.o $(BUILD_DIR)/ane_m2.o $(BUILD_DIR)/ane_v3.o $(BUILD_DIR)/ane_h15.o \
	$(BUILD_DIR)/ane_h15_firmware.o $(BUILD_DIR)/ane_sha256.o $(BUILD_DIR)/ane_h18_resident.o \
	$(BUILD_DIR)/ane_h18res.o

.PHONY: libane libane.so install uninstall clean

libane: $(OBJECTS)
	ld -r $(OBJECTS) -o $(BUILD_DIR)/${LIB_NAME}.o
	ar rcs $(BUILD_DIR)/${LIB_NAME}.a $(BUILD_DIR)/${LIB_NAME}.o

libane.so: $(OBJECTS)
	$(CC) -shared -o $(BUILD_DIR)/${LIB_NAME}.so $(OBJECTS) -ldrm

$(BUILD_DIR)/%.o : $(SRC_DIR)/%.c ane.h ane_m2.h ane_v3.h ane_h15.h ane_f16.h ane_sha256.h ane_latency.h ../ane/src/uapi/drm/ane_accel.h
	@mkdir -p $(BUILD_DIR)
	$(CC) $(CFLAGS) $(LIBS) -c $< -o $@

$(BUILD_DIR)/ane_h15_firmware.o: ../ane/h15/ane_h15_fw_pins.h ../ane/h15/ane_h15_fw_layout.h
$(BUILD_DIR)/ane_h18_resident.o: ane_h18_resident.h ../ane/h18/ane_h18_res_uapi.h
$(BUILD_DIR)/ane_h18res.o: ane_h18res.h ../ane/h18/ane_h18_res_uapi.h

install: libane
	install $(BUILD_DIR)/${LIB_NAME}.a ${DESTDIR}/usr/lib
	mkdir -p ${DESTDIR}/usr/include/${LIB_NAME}
	cp ane.h ane_h15.h ane_h18_resident.h ane_h18res.h ane_f16.h ${DESTDIR}/usr/include/${LIB_NAME}

uninstall:
	rm -f ${DESTDIR}/usr/lib/${LIB_NAME}.a
	rm -rf ${DESTDIR}/usr/include/${LIB_NAME}

clean:
	rm -f *.o *.a
