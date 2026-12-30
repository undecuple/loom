/* addons/port_kit/native/spurs/pk_sg_ranges.hpp
 *
 * Asking a pk_sg_ranges_fn (pk_stopgap.h) for its whole list, however long: shared by the stopgap adapter and the
 * NULL_ZERO bodies, header-only so that neither needs the other's source file.
 *
 * The first call offers a fixed room on the stack. A callback that answers with more ranges than the room is asked
 * once more with room for one more than it named, on the heap. The second answer must not be larger than the first: a
 * callback that fills whatever room it is given and returns that number has not said how many there are, and is
 * refused. No list is longer than PK_SG_RANGES_LIMIT. Every refusal is a text the caller puts behind its job name. */
#ifndef PK_SG_RANGES_HPP
#define PK_SG_RANGES_HPP

#include "pk_stopgap.h"

#include <cstdio>
#include <memory>
#include <new>

struct pk_sg_range_list {
    pk_sg_range first[PK_SG_MAX_RANGES + 1];
    std::unique_ptr<pk_sg_range[]> more;
    const pk_sg_range* data = first;
    size_t n = 0;

    pk_sg_range_list() = default;
    pk_sg_range_list(const pk_sg_range_list&) = delete;
    pk_sg_range_list& operator=(const pk_sg_range_list&) = delete;

    /* Room for `count` ranges on the heap, or NULL. `data` points at it. */
    pk_sg_range* reserve(size_t count)
    {
        more.reset(new (std::nothrow) pk_sg_range[count ? count : 1]);
        data = more.get();
        return more.get();
    }

    /* The callback's list; `room` (at most PK_SG_MAX_RANGES + 1) is what the first call offers. False: `why` says why. */
    bool ask(pk_sg_ranges_fn fn, const pk_job_args* args, size_t room, char* why, size_t why_size)
    {
        int got = fn(args, first, room);
#ifdef PK_SG_PLANT_RANGES_CUT /* planted fault: a list longer than the first room is cut to it */
        if (got > (int)PK_SG_MAX_RANGES) got = (int)PK_SG_MAX_RANGES;
#endif
        if (got > (int)PK_SG_MAX_RANGES) {
            const int named = got;
            if (over_limit((size_t)named, why, why_size)) return false;
            if (!reserve((size_t)named + 1)) {
                std::snprintf(why, why_size, "named %d ranges and there is no memory for them", named);
                return false;
            }
            got = fn(args, more.get(), (size_t)named + 1);
            if (got > named) {
                std::snprintf(why, why_size, "named %d ranges, then %d when offered more room", named, got);
                return false;
            }
        }
        if (got < 0) {
            std::snprintf(why, why_size, "refused the parameter block");
            return false;
        }
        n = (size_t)got;
        return true;
    }

    static bool over_limit(size_t count, char* why, size_t why_size)
    {
#ifndef PK_SG_PLANT_RANGES_NO_LIMIT /* planted fault: any number of ranges is taken */
        if (count > PK_SG_RANGES_LIMIT) {
            std::snprintf(why, why_size, "named %zu ranges, over the %u words of a local store", count,
                          PK_SG_RANGES_LIMIT);
            return true;
        }
#endif
        (void)count, (void)why, (void)why_size;
        return false;
    }
};

#endif
