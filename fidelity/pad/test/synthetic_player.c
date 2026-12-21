/* A synthetic pad player for compare_pad.py's test, written for this repository (MIT). It is an independent C
 * version of the schedule rules documented in addons/port_kit/input/port_pad.gd, laid out the way compare_pad.py cuts
 * a port's player: the code between the anchor include and the "HLE args" comment. No port code is copied. */
#include <stdio.h>

#include "pad_script_anchor.h"
#include <ctype.h>
#include <math.h>

#define PAD_MAX 1024
typedef struct { double at, duration, start; unsigned mask; unsigned char axes[6]; int order, remaining; } PadEvent;
typedef struct {
    PadEvent ev[PAD_MAX];
    int n, dropped, bad, seq;
    unsigned prev_mask;
    double last;
    PadAnchor anchor;
} PadScript;

static char *pad_script_read_file(const char *path) {
    FILE *f = fopen(path, "rb");
    if (!f) return NULL;
    char *text = malloc(1 << 20);
    size_t size = text ? fread(text, 1, (1 << 20) - 1, f) : 0;
    fclose(f);
    if (text) text[size] = 0;
    return text;
}

static int number(const char *s, size_t len, double *out) {
    char buf[64], *end;
    if (!len || len >= sizeof buf) return 0;
    memcpy(buf, s, len);
    buf[len] = 0;
    *out = strtod(buf, &end);
    return *end == 0 && isfinite(*out);
}

static int token(PadScript *p, const char *s, size_t len) {
    if (*s == '@') { p->anchor.set = 1; return 1; }
    const char *colon = memchr(s, ':', len);
    PadEvent e = {0};
    if (!colon || memchr(colon + 1, ':', s + len - colon - 1)) return 0;
    if (!number(s, colon - s, &e.at) || e.at < 0) return 0;
    const char *v = colon + 1, *slash = memchr(v, '/', s + len - v);
    size_t vlen = (slash ? slash : s + len) - v;
    e.duration = -1;
    if (slash) {
        if (memchr(slash + 1, '/', s + len - slash - 1)) return 0;
        if (!number(slash + 1, s + len - slash - 1, &e.duration) || e.duration < 0) return 0;
    }
    int commas = 0;
    for (size_t i = 0; i < vlen; i++) commas += v[i] == ',';
    if (commas == 0) {
        size_t i = (vlen > 2 && v[0] == '0' && (v[1] == 'x' || v[1] == 'X')) ? 2 : 0;
        if (vlen > 6 || i == vlen) return 0;
        unsigned mask = 0;
        for (; i < vlen; i++) {
            if (!isxdigit((unsigned char)v[i])) return 0;
            mask = mask * 16 + (isdigit((unsigned char)v[i]) ? v[i] - '0' : (tolower(v[i]) - 'a' + 10));
        }
        if (mask == 0 || mask > 65535) return 0;
        e.mask = mask;
    } else if (commas == 3 || commas == 5) {
        const char *at = v;
        for (int i = 0; i <= commas; i++) {
            const char *comma = memchr(at, ',', v + vlen - at);
            const char *stop = comma ? comma : v + vlen;
            double value;
            if (!number(at, stop - at, &value) || fabs(value) > 1 || (i >= 4 && value < 0)) return 0;
            double scaled = i >= 4 ? value * 255 : 128 + value * 128;
            int byte = (int)(scaled + 0.5);
            e.axes[i] = byte > 255 ? 255 : byte;
            at = stop + 1;
        }
        if (e.duration < 0) e.duration = 1.0;
    } else {
        return 0;
    }
    if (p->n >= PAD_MAX) { p->dropped = 1; return 1; }
    e.remaining = 40;
    p->ev[p->n++] = e;
    return 1;
}

static void pad_script_parse(PadScript *p, const char *text) {
    memset(p, 0, sizeof *p);
    p->last = -1;
    while (*text) {
        const char *line_end = strchr(text, '\n');
        if (!line_end) line_end = text + strlen(text);
        const char *hash = memchr(text, '#', line_end - text);
        const char *stop = hash ? hash : line_end;
        const char *at = text;
        while (at < stop) {
            while (at < stop && (*at == ' ' || *at == '\t' || *at == '\r')) at++;
            const char *start = at;
            while (at < stop && *at != ' ' && *at != '\t' && *at != '\r') at++;
            if (at > start && !token(p, start, at - start)) p->bad = 1;
        }
        text = *line_end ? line_end + 1 : line_end;
    }
}

static void pad_script_poll(PadScript *p, double t, unsigned *mask_out, unsigned char axes_out[6], int *set_out) {
    if (!p->n || !isfinite(t) || t < 0 || t < p->last) return;
    p->last = t;
    int blocked = 0, newest = 0;
    unsigned mask = 0;
    unsigned char axes[6] = {128, 128, 128, 128, 0, 0};
    for (int i = 0; i < p->n; i++) {
        PadEvent *e = &p->ev[i];
        if (e->order == 0) {
            if (t < e->at) continue;
            if (e->mask) {
                int wait = blocked || (p->prev_mask & e->mask);
                blocked = 1;
                if (wait) continue;
            }
            e->order = ++p->seq;
            e->start = t;
        }
        if (e->duration < 0) {
            if (e->remaining == 0) continue;
            e->remaining--;
        } else if (t - e->start > e->duration) {
            continue;
        }
        if (e->mask) mask |= e->mask;
        else if (e->order > newest) { newest = e->order; memcpy(axes, e->axes, 6); }
    }
    if (axes[4] > 127) mask |= 0x0100;
    if (axes[5] > 127) mask |= 0x0200;
    p->prev_mask = mask;
    *mask_out = mask;
    memcpy(axes_out, axes, 6);
    *set_out = newest > 0;
}

/* HLE args are GUEST pointers in a real player; nothing past this line is cut. */
