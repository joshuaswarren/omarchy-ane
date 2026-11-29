/* NE-06 sim: accel-node registration bookkeeping, userspace harness.
   Mirrors the kernel-side register/unregister pair without the DRM accel
   framework; used by make sim targets so the node lifecycle is testable
   on any host. */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define ACCEL_N_MAX 4

struct accel_node {
	int registered;
	int engine_index; /* ANE0 = 0, ANE1 = 1 (the selector) */
	char name[32];
};

static struct accel_node nodes[ACCEL_N_MAX];

/* register: returns the accelN minor index, or -1 when full (fail closed) */
int ane_h18_accel_register(int engine_index)
{
	for (int i = 0; i < ACCEL_N_MAX; i++) {
		if (!nodes[i].registered) {
			nodes[i].registered = 1;
			nodes[i].engine_index = engine_index;
			snprintf(nodes[i].name, sizeof(nodes[i].name), "accel%d", i);
			return i;
		}
	}
	return -1;
}

/* unregister: returns 0 when the node existed, -1 otherwise (fail closed) */
int ane_h18_accel_unregister(int minor)
{
	if (minor < 0 || minor >= ACCEL_N_MAX || !nodes[minor].registered)
		return -1;
	nodes[minor].registered = 0;
	return 0;
}

/* ANE1 engine selector: 1 when engine_index selects the ANE1 engine */
int ane_h18_accel_is_ane1(int minor)
{
	return minor >= 0 && minor < ACCEL_N_MAX && nodes[minor].registered &&
	       nodes[minor].engine_index == 1;
}

int main(void)
{
	int m0 = ane_h18_accel_register(0);
	int m1 = ane_h18_accel_register(1);
	if (m0 != 0 || m1 != 1) { printf("FAIL register minors\n"); return 1; }
	if (!ane_h18_accel_is_ane1(m1)) { printf("FAIL ane1 selector\n"); return 1; }
	if (ane_h18_accel_is_ane1(m0)) { printf("FAIL ane0 misselected\n"); return 1; }
	if (ane_h18_accel_unregister(m1) != 0) { printf("FAIL unregister\n"); return 1; }
	if (ane_h18_accel_unregister(m1) != -1) { printf("FAIL double unregister\n"); return 1; }
	/* fail closed when full */
	int last = -1;
	for (int i = 0; i < ACCEL_N_MAX + 2; i++)
		last = ane_h18_accel_register(0);
	if (last != -1) { printf("FAIL overflow not refused\n"); return 1; }
	printf("NE-06 ACCEL SIM PASS\n");
	return 0;
}
