/* Shared hand-off tree matchers + the flattened-ADT walker used by
 * rung 0 under the chainload entry (entry_mode == 0, x0 = BootArgs,
 * boot_args.devtree = ADT phys, +0x68 = devtree_size). Record layout
 * per tools/ane_adt_scan.py: node = u32 nprops, u32 nchild, then
 * nprops records of char name[32] + u32 size (&0x7fffffff) + value
 * padded to 4, then nchild nested nodes — all little-endian. The
 * header carries no total size, so every offset is bounded by
 * devtree_size (callers pass a 16 MiB cap when the field is 0).
 *
 * Included by payload.c (target) and test_adt_walk.c (host); both
 * define puts_/put_hex before the include. */

#ifndef ADT_H
#define ADT_H

/* The handed-over trees carry ADT node names verbatim: "ane0" (and
 * "ane1" on dual-ANE parts), "dart-ane0" — not the Linux-style
 * "ane@419600000" unit-address form. Accept a digit or '@' (or end)
 * after the prefix; the earlier NUL/'@'-only matcher missed the real
 * nodes and the walk found nothing (BMN-AUDIT-4). */
static int name_is_ane(const char *n)
{
	return n[0] == 'a' && n[1] == 'n' && n[2] == 'e' &&
	       (n[3] == 0 || n[3] == '@' || (n[3] >= '0' && n[3] <= '9'));
}

static int name_is_dartane(const char *n)
{
	return n[0] == 'd' && n[1] == 'a' && n[2] == 'r' && n[3] == 't' &&
	       n[4] == '-' && n[5] == 'a' && n[6] == 'n' && n[7] == 'e' &&
	       (n[8] == 0 || n[8] == '@' || (n[8] >= '0' && n[8] <= '9'));
}

static int name_has_prefix(const char *n, const char *pfx)
{
	while (*pfx)
		if (*n++ != *pfx++)
			return 0;
	return 1;
}

/* Captured from the dart-ane node's dapf-instance-* properties during
 * rung 0: raw 0x34-byte slices, as many as fit. T8152 record layout is
 * unconfirmed (the T6021 m1n1 order is the only one on file), so rung 3
 * dumps them for the receipt and writes nothing. */
#define DAPF_SLICE_BYTES	52
#define DAPF_MAX_SLICES		8

#define ADT_PROPS_MAX	4096
#define ADT_DEPTH_MAX	16
#define ADT_SIZE_CAP	(16U << 20)

static uint32_t adt_le32(const void *p)
{
	const uint8_t *b = p;
	return b[0] | ((uint32_t)b[1] << 8) | ((uint32_t)b[2] << 16) |
		((uint32_t)b[3] << 24);
}

static uint64_t adt_le64(const void *p)
{
	return (uint64_t)adt_le32(p) |
		((uint64_t)adt_le32((const uint8_t *)p + 4) << 32);
}

/* Bounded strlen inside a property value or the 32-byte name field. */
static uint32_t adt_strnlen(const uint8_t *p, uint32_t n)
{
	uint32_t i;
	for (i = 0; i < n; i++)
		if (!p[i])
			break;
	return i;
}

struct adt_walk_ctx {
	uint8_t *dapf;
	unsigned int *dapf_n;
	int found;
};

/* Second pass over one node's property records: print the fields the
 * FDT walk prints and fill the DAPF slices. Every read is bounded by
 * `end` (the records were already validated in the first pass). */
static void adt_dump_props(const uint8_t *props, const uint8_t *end,
			   const char *name, int in_ane, int in_dart,
			   struct adt_walk_ctx *cx, uint32_t nprops)
{
	const uint8_t *q = props;
	uint32_t i;

	if (in_ane) {
		cx->found++;
		puts_("rung0: ane node: "); puts_(name); puts_("\n");
	}
	if (in_dart) {
		puts_("rung0: dart node: "); puts_(name); puts_("\n");
	}
	for (i = 0; i < nprops; i++) {
		char pn[33];
		uint32_t plen, j, s, n_sl, e, n_ent;

		if (q + 36 > end)
			return;
		for (j = 0; j < 32; j++)
			pn[j] = q[j];
		pn[adt_strnlen(q, 32)] = 0;
		plen = adt_le32(q + 32) & 0x7fffffffU;
		q += 36;
		if (q + plen > end)
			return;
		if (in_ane) {
			if (name_has_prefix(pn, "ane-type") && !pn[8] && plen == 4)
				put_hex("  ane-type       ", adt_le32(q));
			else if (name_has_prefix(pn, "reg") && !pn[3] &&
				 plen && plen % 16 == 0) {
				n_ent = plen / 16;
				put_hex("  reg entries    ", n_ent);
				for (e = 0; e < n_ent && e < 10; e++) {
					put_hex("    base         ", adt_le64(q + e * 16));
					put_hex("    size         ", adt_le64(q + e * 16 + 8));
				}
			} else if (name_has_prefix(pn, "powe") ||
				   name_has_prefix(pn, "psd")) {
				put_hex("  prop ", 0);
				puts_("    ");
				puts_(pn);
				put_hex(" len ", plen);
			}
		}
		if (in_dart && name_has_prefix(pn, "dapf-instance-")) {
			n_sl = plen / DAPF_SLICE_BYTES;
			puts_("  dapf prop "); puts_(pn);
			put_hex(" len ", plen);
			for (s = 0; s < n_sl && *cx->dapf_n < DAPF_MAX_SLICES; s++) {
				for (j = 0; j < DAPF_SLICE_BYTES; j++)
					cx->dapf[*cx->dapf_n * DAPF_SLICE_BYTES + j] =
						q[s * DAPF_SLICE_BYTES + j];
				(*cx->dapf_n)++;
			}
		}
		q += (plen + 3) & ~3U;
	}
}

/* Returns the offset just past this node, or 0 on malformed input. */
static uint64_t adt_walk_node(const uint8_t *blob, uint64_t off,
			      uint64_t size, int depth,
			      struct adt_walk_ctx *cx)
{
	const uint8_t *base = blob + off, *end = blob + size, *q;
	uint32_t nprops, nchild, i, j;
	char name[33];
	uint32_t nlen = 0;
	const uint8_t *np;

	if (depth > ADT_DEPTH_MAX || off + 8 > size)
		return 0;
	nprops = adt_le32(base);
	nchild = adt_le32(base + 4);
	if (nprops > ADT_PROPS_MAX || nchild > ADT_PROPS_MAX)
		return 0;
	q = base + 8;

	/* pass 1: validate records and find the node's own name */
	name[0] = 0;
	for (i = 0; i < nprops; i++) {
		uint32_t plen;
		if (q + 36 > end)
			return 0;
		plen = adt_le32(q + 32) & 0x7fffffffU;
		if (q + 36 + plen > end)
			return 0;
		if (q[0] == 'n' && q[1] == 'a' && q[2] == 'm' && q[3] == 'e' &&
		    !q[4] && plen) {
			nlen = adt_strnlen(q + 36, plen);
			if (nlen > 32)
				nlen = 32;
			for (j = 0; j < nlen; j++)
				name[j] = q[36 + j];
			name[nlen] = 0;
		}
		q += 36 + ((plen + 3) & ~3U);
	}

	if (nlen && (name_is_ane(name) || name_is_dartane(name)))
		adt_dump_props(base + 8, end, name, name_is_ane(name),
			       name_is_dartane(name), cx, nprops);

	np = q;
	for (i = 0; i < nchild; i++) {
		uint64_t next = adt_walk_node(blob, (uint64_t)(np - blob),
					      size, depth + 1, cx);
		if (!next)
			return 0;
		np = blob + next;
	}
	return (uint64_t)(np - blob);
}

/* Walk the flattened ADT: prints "rung0: adt @..", then the
 * ane- and dart-ane- node dumps, and fills dapf slices. Returns the
 * ane-node count, or -1 when the blob is malformed. */
static int adt_dump_nodes(const uint8_t *blob, uint64_t size,
			  uint8_t *dapf, unsigned int *dapf_n)
{
	struct adt_walk_ctx cx;

	cx.dapf = dapf;
	cx.dapf_n = dapf_n;
	cx.found = 0;
	if (!blob)
		return -1;
	if (!size || size > ADT_SIZE_CAP)
		size = ADT_SIZE_CAP;
	if (size < 8 || adt_le32(blob) > ADT_PROPS_MAX ||
	    adt_le32(blob + 4) > ADT_PROPS_MAX)
		return -1;
	put_hex("rung0: adt @", (uint64_t)(uintptr_t)blob);
	if (!adt_walk_node(blob, 0, size, 0, &cx))
		return -1;
	if (!cx.found)
		puts_("rung0: no ane node in the handed-over ADT\n");
	return cx.found;
}

#endif
