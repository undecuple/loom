/* Weft replay's C pad driver: polls a pad player (cut from its source into pad_script_cut.inc, the way
 * fidelity/pad/compare_pad.py cuts it) once per listed tick, at (double)tick / 60 seconds, and writes one row per poll:
 * "tick b0 .. b8" in decimal (mask low, mask high, analog, LX, LY, RX, RY, L2, R2).
 * Usage: poll_ticks SCHEDULE TICKS OUT. TICKS holds the tick indices, whitespace-separated, in calling order.
 * Written for this repository (MIT). */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define PAD_ANCHOR_NO_FS_HOOK 1
#include "pad_script_cut.inc"

int main(int argc, char **argv) {
    if (argc != 4) return 2;
    char *text = pad_script_read_file(argv[1]);
    if (!text) return 2;
    static PadScript script;
    pad_script_parse(&script, text);
    free(text);
    if (!script.n || script.dropped || script.bad || script.anchor.set) return 2;
    FILE *ticks = fopen(argv[2], "r");
    FILE *out = fopen(argv[3], "w");
    if (!ticks || !out) return 2;
    long tick;
    while (fscanf(ticks, "%ld", &tick) == 1) {
        if (tick < 0 || tick > 100000) return 2;
        unsigned mask = 0;
        int set = 0;
        unsigned char axes[6] = {128, 128, 128, 128, 0, 0};
        pad_script_poll(&script, (double)tick / 60, &mask, axes, &set);
        fprintf(out, "%ld %u %u %d %u %u %u %u %u %u\n", tick, mask & 255, mask >> 8, set, axes[0], axes[1], axes[2],
                axes[3], axes[4], axes[5]);
    }
    if (!feof(ticks) || fclose(ticks) || fclose(out)) return 1;
    return 0;
}
