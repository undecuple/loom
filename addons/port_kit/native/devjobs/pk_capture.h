/* addons/port_kit/native/devjobs/pk_capture.h  (developer-only: never in player builds)
 *
 * Record capture: run one job call through a recording io and write it as a PKJREC01 record (pk_jrec.h, unit
 * "job:<key>") that the devjobs gate replays. A developer build of a port calls pkdev::capture_job in place of
 * pk_jobs_run during a replay run, with the body it runs today (a stopgap, or the frozen port's code run as an
 * oracle) as the reference; devjobs/capture.py then collects the records, gates the native bodies on them and
 * shrinks any that fail.
 *
 * What a record holds:
 *   in.params, in.consts   the call's parameter block and constant blob;
 *   in.mem                 every guest byte the call touched, as it was before the call: bytes it read, and the old
 *                          value of every byte it wrote or swapped (so a body that writes and then reads back sees
 *                          its own write on replay, and the record still says what memory held before);
 *   out.mem                every byte the call wrote (puts and stored CASes), with its final value;
 *   out.status             the body's status, big-endian u32;
 *   out.events             each event-flag set in order: big-endian u64 address and u16 bits.
 * The gate's recorded memory (pk_memio.h) gives back exactly these: a native body that reads anything else is a miss.
 *
 * Records of a real run hold game bytes: they belong in the port's ignored local/ folder, never in a commit. */
#ifndef PK_CAPTURE_H
#define PK_CAPTURE_H

#include "../spurs/pk_job.h"
#include "pk_jrec.h"

#include <string>

namespace pkdev {

/* Run `key` with pk_jobs_run through a recording copy of `io` (every member forwarded, NULL members kept NULL) and
 * build its record. Returns the body's status. */
int capture_job_record(uint32_t key, const pk_job_args* args, const pk_job_io* io, Record& out);

/* capture_job_record, then write the record into `dir` as job_<tt>_<llllll>-<content hash>.pkjr (identical calls
 * give one file). *path receives the file; on a write failure *err is set and *path is empty. Returns the body's
 * status either way: a capture never changes what the run does. */
int capture_job(uint32_t key, const pk_job_args* args, const pk_job_io* io, const std::string& dir, std::string* path,
                std::string* err);

} // namespace pkdev
#endif
