/* Rung 0's kernel-entry walk: the handed-over FDT is parsed for
 * the ane and dartane nodes (dapf-instance-* slices collected for
 * rung 3, reg and ane-type logged), and the chainload entry falls
 * back to adt.h's ADT record walk or the documented constants.
 * Shared verbatim by payload.c and test_rung0_fdt.c; adt.h and the
 * adt_dapf arrays must precede this include; fdt_ptr, entry_mode
 * and fdt_size are supplied by both sides. */

#define FDT_MAGIC	0xd00dfeedU
#define FDT_BEGIN_NODE	1U
#define FDT_END_NODE	2U
#define FDT_PROP	3U
#define FDT_NOP		4U
#define FDT_END		9U

static uint32_t be32(const void *p)
{
	const uint8_t *b = p;
	return ((uint32_t)b[0] << 24) | ((uint32_t)b[1] << 16) | ((uint32_t)b[2] << 8) | b[3];
}

static uint64_t be64(const void *p)
{
	return ((uint64_t)be32(p) << 32) | be32((const uint8_t *)p + 4);
}

/* Minimal walker: find every node named ane* and dump its props —
 * T8152 ships ane0 and ane1, and the spec asks for `ane*` props, not
 * the first match (BMN-AUDIT-4). The handed-over DTB uses standard
 * FDT layout (off_mem_rsvmap, off_dt_struct, off_dt_strings from the
 * header). */
static int rung0_adt(void)
{
	uint8_t *fdt = (uint8_t *)fdt_ptr;
	uint32_t *tok, *end;
	const char *strs;
	int in_ane = 0, in_dart = 0, depth = 0, ane_depth = 0, dart_depth = 0, found = 0;

	if (!fdt || be32(fdt) != FDT_MAGIC) {
		int adt_rc = -1;
		if (entry_mode)
			puts_("rung0: no FDT in x0 — constants fallback\n");
		else if (!fdt ||
			 (adt_rc = adt_dump_nodes(fdt, fdt_size, adt_dapf,
						  &adt_dapf_slices)) < 0)
			puts_("rung0: chainload ADT hand-off (no ADT parse) —"
			      " constants fallback\n");
		else if (!adt_rc)
			return 0;	/* walked ADT, no ane* node: same FAIL as FDT */
		return 1;	/* documented constants fallback: the rung is green */
	}
	put_hex("rung0: fdt @", fdt_ptr);
	tok = (uint32_t *)(fdt + be32(fdt + 8));
	end = (uint32_t *)(fdt + be32(fdt + 8) + be32(fdt + 36));	/* size_dt_struct */
	strs = (const char *)fdt + be32(fdt + 12);

	while (tok < end) {
		uint32_t t = be32(tok++);
		if (t == FDT_NOP)
			continue;
		if (t == FDT_END)
			break;
		if (t == FDT_BEGIN_NODE) {
			const char *n = (const char *)tok;
			depth++;
			if (name_is_ane(n) && !in_ane) {
				found = 1; in_ane = 1; ane_depth = depth;
				puts_("rung0: ane node: "); puts_(n); puts_("\n");
			}
			if (name_is_dartane(n) && !in_dart) {
				in_dart = 1; dart_depth = depth;
				puts_("rung0: dart node: "); puts_(n); puts_("\n");
			}
			while (*n++)
				;
			tok = (uint32_t *)(((uintptr_t)n + 3) & ~3UL);
			continue;
		}
		if (t == FDT_END_NODE) {
			if (in_ane && depth == ane_depth)
				in_ane = 0;
			if (in_dart && depth == dart_depth)
				in_dart = 0;
			depth--;
			continue;
		}
		if (t == FDT_PROP) {
			uint32_t len = be32(tok), off = be32(tok + 1);
			const uint8_t *val = (const uint8_t *)(tok + 2);
			const char *pn = strs + off;
			if (in_dart && name_has_prefix(pn, "dapf-instance-")) {
				unsigned int i, n_sl = len / DAPF_SLICE_BYTES;
				puts_("  dapf prop "); puts_(pn);
				put_hex(" len ", len);
				for (i = 0; i < n_sl && adt_dapf_slices < DAPF_MAX_SLICES; i++) {
					unsigned int j;
					for (j = 0; j < DAPF_SLICE_BYTES; j++)
						adt_dapf[adt_dapf_slices * DAPF_SLICE_BYTES + j] =
							val[i * DAPF_SLICE_BYTES + j];
					adt_dapf_slices++;
				}
			}
			if (in_ane) {
				if (pn[0] == 'a' && pn[1] == 'n' && pn[2] == 'e' && pn[3] == '-' &&
				    pn[4] == 't' && len == 4)
					put_hex("  ane-type       ", be32(val));
				else if (pn[0] == 'r' && pn[1] == 'e' && pn[2] == 'g' && pn[3] == 0) {
					unsigned int i, n_ent = len / 16;
					put_hex("  reg entries    ", n_ent);
					for (i = 0; i < n_ent && i < 10; i++) {
						put_hex("    base         ", be64(val + i * 16));
						put_hex("    size         ", be64(val + i * 16 + 8));
					}
				} else if ((pn[0] == 'p' && pn[1] == 'o' && pn[2] == 'w' && pn[3] == 'e') ||
					   (pn[0] == 'p' && pn[1] == 's' && pn[2] == 'd')) {
					put_hex("  prop ", 0);
					puts_("    ");
					puts_(pn);
					put_hex(" len ", len);
				}
			}
			tok += 2 + (len + 3) / 4;
			continue;
		}
		break;	/* unknown token: stop */
	}
	if (!found) {
		puts_("rung0: no ane node in the handed-over FDT\n");
		return 0;	/* a walked FDT with no ane* node fails the rung */
	}
	return 1;
}
