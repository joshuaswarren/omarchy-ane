/* Host-sharable console helpers over the site-provided uart_putc
 * seam. Extracted verbatim from payload.c. */

static void puts_(const char *s)
{
	while (*s) {
		if (*s == '\n')
			uart_putc('\r');
		uart_putc(*s++);
	}
}
static void put_hex(uint64_t v, int digits)
{
	const char *h = "0123456789abcdef";
	for (int i = digits - 1; i >= 0; i--)
		uart_putc(h[(v >> (i * 4)) & 0xf]);
}
static void put_u32(uint32_t v) { put_hex(v, 8); }
