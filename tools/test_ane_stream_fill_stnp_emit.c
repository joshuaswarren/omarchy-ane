// SPDX-License-Identifier: MIT
#include <stdint.h>
#include "ane_stream_fill.h"

void ane_stream_fill_stnp_emit(unsigned char *p, uint64_t n, uint32_t req,
			       uint64_t seed)
{
	ane_stream_fill(p, n, req, seed);
}
