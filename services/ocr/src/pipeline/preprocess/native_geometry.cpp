#include <algorithm>
#include <cmath>
#include <cstdint>
#include <mutex>
#include <vector>

#ifdef __APPLE__
#include <dispatch/dispatch.h>
#endif

namespace {

constexpr double kPi = 3.14159265358979323846;

double score_sparse_angle(
    const std::vector<float>& px,
    const std::vector<float>& py,
    int32_t side,
    float angle_deg
) {
    const double rad = static_cast<double>(angle_deg) * (kPi / 180.0);
    const float c = static_cast<float>(std::cos(rad));
    const float s = static_cast<float>(std::sin(rad));
    const float half = static_cast<float>(side) * 0.5f;

    std::vector<int32_t> hx(static_cast<size_t>(side), 0);
    std::vector<int32_t> hy(static_cast<size_t>(side), 0);

    const size_t n = px.size();
    for (size_t i = 0; i < n; ++i) {
        const float x = px[i];
        const float y = py[i];
        // OpenCV getRotationMatrix2D((cx, cy), +angle, 1.0) in image coords (+y down).
        const int32_t rx = static_cast<int32_t>(std::lround(x * c + y * s + half));
        const int32_t ry = static_cast<int32_t>(std::lround(-x * s + y * c + half));
        if (rx >= 0 && rx < side) {
            hx[static_cast<size_t>(rx)] += 1;
        }
        if (ry >= 0 && ry < side) {
            hy[static_cast<size_t>(ry)] += 1;
        }
    }

    double sx = 0.0;
    double sy = 0.0;
    for (int32_t i = 1; i < side; ++i) {
        const double dx = static_cast<double>(hx[static_cast<size_t>(i)] - hx[static_cast<size_t>(i - 1)]);
        const double dy = static_cast<double>(hy[static_cast<size_t>(i)] - hy[static_cast<size_t>(i - 1)]);
        sx += dx * dx;
        sy += dy * dy;
    }
    return sx > sy ? sx : sy;
}

template <typename Fn>
void parallel_for(size_t count, Fn&& fn) {
#ifdef __APPLE__
    dispatch_apply(count, DISPATCH_APPLY_AUTO, ^(size_t i) {
        fn(i);
    });
#else
    for (size_t i = 0; i < count; ++i) {
        fn(i);
    }
#endif
}

struct SlabPool {
    size_t slab_bytes = 0;
    size_t max_slabs = 0;
    size_t in_use = 0;
    size_t reuses = 0;
    std::vector<uint8_t*> free_list;
    std::vector<uint8_t*> owned;
    std::mutex mu;
};

}  // namespace

extern "C" float estimate_skew_binary_u8(
    const uint8_t* ink,
    int32_t height,
    int32_t width,
    float max_angle
) {
    if (!ink || height <= 0 || width <= 0 || max_angle <= 0.0f) {
        return 0.0f;
    }

    const float cx = static_cast<float>(width) * 0.5f;
    const float cy = static_cast<float>(height) * 0.5f;

    std::vector<float> px;
    std::vector<float> py;
    px.reserve(static_cast<size_t>(height) * static_cast<size_t>(width) / 16);
    py.reserve(px.capacity());

    for (int32_t y = 0; y < height; ++y) {
        const uint8_t* row = ink + static_cast<size_t>(y) * static_cast<size_t>(width);
        const float dy = static_cast<float>(y) - cy;
        for (int32_t x = 0; x < width; ++x) {
            if (row[x] > 0) {
                px.push_back(static_cast<float>(x) - cx);
                py.push_back(dy);
            }
        }
    }
    if (px.empty()) {
        return 0.0f;
    }

    const int32_t side = static_cast<int32_t>(std::hypot(static_cast<float>(height), static_cast<float>(width))) + 2;

    std::vector<float> coarse_angles;
    for (float a = -max_angle; a < max_angle + 0.5f; a += 1.0f) {
        coarse_angles.push_back(a);
    }
    std::vector<double> coarse_scores(coarse_angles.size(), 0.0);
    parallel_for(coarse_angles.size(), [&](size_t i) {
        coarse_scores[i] = score_sparse_angle(px, py, side, coarse_angles[i]);
    });

    size_t best_ci = 0;
    for (size_t i = 1; i < coarse_scores.size(); ++i) {
        if (coarse_scores[i] > coarse_scores[best_ci]) {
            best_ci = i;
        }
    }
    const float best_coarse = coarse_angles[best_ci];

    std::vector<float> fine_angles;
    for (float a = best_coarse - 0.8f; a < best_coarse + 0.9f; a += 0.2f) {
        fine_angles.push_back(a);
    }
    std::vector<double> fine_scores(fine_angles.size(), 0.0);
    parallel_for(fine_angles.size(), [&](size_t i) {
        fine_scores[i] = score_sparse_angle(px, py, side, fine_angles[i]);
    });

    size_t best_fi = 0;
    for (size_t i = 1; i < fine_scores.size(); ++i) {
        if (fine_scores[i] > fine_scores[best_fi]) {
            best_fi = i;
        }
    }
    const float best = fine_angles[best_fi];
    const double zero_score = score_sparse_angle(px, py, side, 0.0f);
    return fine_scores[best_fi] > 1.1 * zero_score ? best : 0.0f;
}

extern "C" void* slab_pool_create(size_t slab_bytes, size_t max_slabs) {
    if (slab_bytes == 0 || max_slabs == 0) {
        return nullptr;
    }
    auto* pool = new SlabPool();
    pool->slab_bytes = slab_bytes;
    pool->max_slabs = max_slabs;
    pool->free_list.reserve(max_slabs);
    pool->owned.reserve(max_slabs);
    return pool;
}

extern "C" uint8_t* slab_pool_acquire(void* handle) {
    if (!handle) {
        return nullptr;
    }
    auto* pool = static_cast<SlabPool*>(handle);
    std::lock_guard<std::mutex> lock(pool->mu);
    if (!pool->free_list.empty()) {
        uint8_t* ptr = pool->free_list.back();
        pool->free_list.pop_back();
        pool->in_use += 1;
        pool->reuses += 1;
        return ptr;
    }
    if (pool->owned.size() >= pool->max_slabs) {
        return nullptr;
    }
    auto* ptr = new uint8_t[pool->slab_bytes];
    pool->owned.push_back(ptr);
    pool->in_use += 1;
    return ptr;
}

extern "C" void slab_pool_release(void* handle, uint8_t* ptr) {
    if (!handle || !ptr) {
        return;
    }
    auto* pool = static_cast<SlabPool*>(handle);
    std::lock_guard<std::mutex> lock(pool->mu);
    if (pool->in_use > 0) {
        pool->in_use -= 1;
    }
    pool->free_list.push_back(ptr);
}

extern "C" void slab_pool_stats(void* handle, size_t* total_out, size_t* in_use_out, size_t* reuses_out) {
    if (!handle) {
        return;
    }
    auto* pool = static_cast<SlabPool*>(handle);
    std::lock_guard<std::mutex> lock(pool->mu);
    if (total_out) *total_out = pool->owned.size();
    if (in_use_out) *in_use_out = pool->in_use;
    if (reuses_out) *reuses_out = pool->reuses;
}

extern "C" void slab_pool_destroy(void* handle) {
    if (!handle) {
        return;
    }
    auto* pool = static_cast<SlabPool*>(handle);
    for (uint8_t* ptr : pool->owned) {
        delete[] ptr;
    }
    delete pool;
}
