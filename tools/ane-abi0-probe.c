#include <unistd.h>
#include <stdio.h>
#include "ane.h"
int main(void) {
	for (int d = 0; d < 4; d++) {
		struct ane_dev_info info = {0};
		int r = ane_device_info(d, &info);
		if (r < 0) { printf("dev %d: ane_device_info rc=%d\n", d, r); continue; }
		printf("dev %d: fd=%d abi_major=%d chip_family=%u\n", d, info.fd, info.abi_major, info.chip_family);
		close(info.fd);
	}
	return 0;
}
