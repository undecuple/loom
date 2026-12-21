/* compare_pad.py's driver: polls a port's own pad player (cut from its source into pad_script_cut.inc) at HZ for
 * SECONDS and writes each state as 9 bytes (mask low, mask high, analog, 6 axes). Prints "PAD hz events active".
 * Usage: poll SCHEDULE HZ STREAM [SECONDS]. Moved from rc-godot tests/pad_host.c (tooling 015750d) under MIT. */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define PAD_ANCHOR_NO_FS_HOOK 1
#include "pad_script_cut.inc"

int main(int argc, char **argv) {
    if (argc != 4 && argc != 5) return 2;
    int hz = atoi(argv[2]);
    int seconds = argc == 5 ? atoi(argv[4]) : 330;
    if (hz != 30 && hz != 60) return 2;
    if (seconds < 1 || seconds > 3600) return 2;
    char *text = pad_script_read_file(argv[1]);
    if (!text) return 2;
    static PadScript script;
    pad_script_parse(&script, text);
    free(text);
    if (!script.n || script.dropped || script.bad || script.anchor.set) return 2;
    FILE *out = fopen(argv[3], "wb");
    if (!out) return 2;
    int active = 0;
    for (int i = 0; i < hz * seconds; i++) {
        unsigned mask = 0;
        int set = 0;
        unsigned char axes[6] = {128,128,128,128,0,0};
        pad_script_poll(&script, (double)i/hz, &mask, axes, &set);
        if (mask || set) ++active;
        fputc(mask & 255, out);
        fputc(mask >> 8, out);
        fputc(set, out);
        if (fwrite(axes,1,6,out) != 6) return 1;
    }
    if (fclose(out) || script.seq != script.n || !active || script.prev_mask) return 1;
    printf("PAD %d %d %d\n",hz,script.seq,active);
    return 0;
}
