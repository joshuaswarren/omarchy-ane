/* ane-pingpong.c — zero-copy feedback recursion vs copy-rebind, one ANE.
 *
 * Loads one program twice as separate nn instances is refused by the
 * device (single client); this tool instead runs ONE instance and turns
 * its own output surface into its next input by two mechanisms:
 *
 *   dmabuf: export the output channel (PRIME_HANDLE_TO_FD), import it as
 *           the input handle (PRIME_FD_TO_HANDLE) — the next call reads
 *           the same memory it just wrote, no copy, no rebind.
 *   copy:   memcpy the output into the input mmap after every call — the
 *           classical chain rebind, ane-chain style.
 *
 * Both run the same K calls with the same starting input, so the final
 * output digest must match (bit-exact); the wall difference is the
 * copy+rebind cost the dmabuf path removes.
 *
 * Usage: ane-pingpong --anec FILE --hops K --mode dmabuf|copy
 *                     [--digest-file FILE]
 */
#include <errno.h>
#include <fcntl.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

#include "ane.h"

static double now_ms(void)
{
	struct timespec ts;

	clock_gettime(CLOCK_MONOTONIC, &ts);
	return ts.tv_sec * 1000.0 + ts.tv_nsec / 1e6;
}

static uint64_t fnv1a(const void *p, size_t n)
{
	const unsigned char *b = p;
	uint64_t h = 1469598103934665603ULL;

	for (size_t i = 0; i < n; i++) {
		h ^= b[i];
		h *= 1099511628211ULL;
	}
	return h;
}

static void print_digest(const char *tag, const void *p, size_t n)
{
	printf("%s digest fnv64 %016llx (%zu B)\n", tag,
	       (unsigned long long)fnv1a(p, n), n);
}

int main(int argc, char **argv)
{
	const char *anec = NULL, *mode = "dmabuf", *digest_file = NULL;
	uint32_t hops = 100;
	struct ane_nn *nn;
	uint8_t in_bdx, out_bdx;
	size_t in_size, out_size, feed_size;
	int in_saved;
	double t0, t1;
	int err = 0;

	for (int i = 1; i < argc; i++) {
		if (!strcmp(argv[i], "--anec") && i + 1 < argc)
			anec = argv[++i];
		else if (!strcmp(argv[i], "--hops") && i + 1 < argc)
			hops = (uint32_t)strtoul(argv[++i], NULL, 0);
		else if (!strcmp(argv[i], "--mode") && i + 1 < argc)
			mode = argv[++i];
		else if (!strcmp(argv[i], "--digest-file") && i + 1 < argc)
			digest_file = argv[++i];
		else {
			fprintf(stderr, "unknown arg %s\n", argv[i]);
			return 2;
		}
	}
	if (!anec || !hops || (strcmp(mode, "dmabuf") && strcmp(mode, "copy"))) {
		fprintf(stderr, "usage: ane-pingpong --anec FILE --hops K "
			"--mode dmabuf|copy [--digest-file FILE]\n");
		return 2;
	}

	nn = ane_init(anec);
	if (!nn) {
		fprintf(stderr, "ane_init failed\n");
		return 1;
	}
	in_bdx = nn->bind.src[0];
	out_bdx = nn->bind.dst[0];
	in_size = nn->chans[in_bdx].size;
	out_size = nn->chans[out_bdx].size;
	feed_size = in_size < out_size ? in_size : out_size;
	printf("in bdx %u (%zu B), out bdx %u (%zu B), feed %zu B, hops %u, mode %s\n",
	       in_bdx, in_size, out_bdx, out_size, feed_size, hops, mode);

	if (!strcmp(mode, "dmabuf") && out_size < in_size) {
		fprintf(stderr, "dmabuf mode needs out_size >= in_size "
			"(%zu < %zu): the alias would read past the buffer\n",
			out_size, in_size);
		return 1;
	}
	if (!strcmp(mode, "dmabuf")) {
		int fd = ane_chan_export_fd(nn, out_bdx);

		if (fd < 0) {
			fprintf(stderr, "export out channel failed: %s\n",
				strerror(errno));
			return 1;
		}
		in_saved = ane_chan_import_fd(nn, in_bdx, fd);
		close(fd);
		if (in_saved < 0) {
			fprintf(stderr, "import out as in failed: %s\n",
				strerror(errno));
			return 1;
		}
		printf("input handle now aliases the output surface "
		       "(saved handle %d)\n", in_saved);
	}

	/* Non-vacuous inputs: seed the constant (non-fed) sources so the
	 * recurrence produces nonzero data -- the fed input starts zeroed
	 * in both modes, which keeps the fed surface's pre-exec padding
	 * bytes identical (zero) whether in0 aliases out or not. */
	for (uint32_t s = 1; s < nn->anec.src_count; s++) {
		uint8_t b = nn->bind.src[s];
		uint8_t *sm = nn->chans[b].map;
		for (size_t i = 0; i < nn->chans[b].size; i++)
			sm[i] = (uint8_t)(i * 17 + s);
	}

	t0 = now_ms();
	for (uint32_t h = 0; h < hops; h++) {
		if (ane_exec(nn) < 0) {
			fprintf(stderr, "hop %u exec failed\n", h);
			err = 1;
			break;
		}
		if (!strcmp(mode, "copy"))
			memcpy(nn->chans[in_bdx].map, nn->chans[out_bdx].map,
			       feed_size);
	}
	t1 = now_ms();
	printf("%s: %u hops in %.1f ms = %.3f ms/hop\n", mode, hops,
	       t1 - t0, (t1 - t0) / hops);
	print_digest("final-out", nn->chans[out_bdx].map, feed_size);
	if (digest_file) {
		FILE *f = fopen(digest_file, "w");

		if (f) {
			fprintf(f, "mode %s hops %u final-digest fnv64 %016llx\n",
				mode, hops,
				(unsigned long long)fnv1a(nn->chans[out_bdx].map,
							   feed_size));
			fclose(f);
		}
	}

	ane_free(nn);
	return err;
}
