// SPDX-License-Identifier: MIT
/* Copyright 2022 Eileen Yoon <eyn@gmx.com> */

#ifndef __ANE_H__
#define __ANE_H__

/* Cross-instance surface sharing (GEM dmabuf): export a channel's backing
 * buffer as a dmabuf fd (caller closes it), and replace a channel's GEM
 * handle with one imported from a dmabuf fd so a second ane_nn can read or
 * write the same memory with no copy. Replacing an INPUT channel turns a
 * second instance into a zero-copy consumer of the first instance's output;
 * restoring the saved handle returns to private operation. */
int ane_chan_export_fd(struct ane_nn *nn, int bdx);
int ane_chan_import_fd(struct ane_nn *nn, int bdx, int dmabuf_fd);

#if defined(__cplusplus)
}
#endif /* __ANE_H__ */
