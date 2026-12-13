/* Host-sharable console + libc helpers over the site-provided
 * uart_putc seam. Extracted verbatim from payload.c. */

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
static void put_u16(uint16_t v) { put_hex(v, 4); }
static void put_dec(uint32_t v)
{
	char b[10];
	int i = 0;
	do { b[i++] = '0' + v % 10; v /= 10; } while (v);
	while (i) uart_putc(b[--i]);
}

/* ---------- libc bits ---------- */

static void *memcpy_(void *d, const void *s, size_t n)
{
	uint8_t *dd = d;
	const uint8_t *ss = s;
	for (size_t i = 0; i < n; i++) dd[i] = ss[i];
	return d;
}
static void *memset_(void *d, int c, size_t n)
{
	uint8_t *dd = d;
	for (size_t i = 0; i < n; i++) dd[i] = (uint8_t)c;
	return d;
}
