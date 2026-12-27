// SPDX-License-Identifier: MIT
/* Copyright 2026 Joshua Warren */

/*
// CPU harness for tools/ane_f16_add.h. Reads one case per line from stdin and
// prints one result per line, so a Python test can drive every fp16 pair it
// wants without linking the tool into the test process:
//
//   a HA HB   -> "%04x\n"  ane_f16_add_half_away(HA, HB)
//   f HA      -> "%a\n"    ane_f16_to_f64(HA) as a C99 hex float
//
// No ANE, no device, no dispatch: this only calls the reference arithmetic.
*/

#include <stdint.h>
#include <stdio.h>

#include "ane_f16_add.h"

int main(void)
{
	char op;
	unsigned a, b;

	while (scanf(" %c", &op) == 1) {
		if (op == 'a') {
			if (scanf("%x %x", &a, &b) != 2)
				return 2;
			printf("%04x\n",
			       ane_f16_add_half_away((uint16_t)a, (uint16_t)b));
		} else if (op == 'f') {
			if (scanf("%x", &a) != 1)
				return 2;
			printf("%a\n", ane_f16_to_f64((uint16_t)a));
		} else {
			return 2;
		}
	}
	return 0;
}
