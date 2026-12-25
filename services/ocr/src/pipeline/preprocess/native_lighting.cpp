#include <algorithm>
#include <cmath>
#include <cstdint>
#include <vector>

#ifdef __APPLE__
#include <dispatch/dispatch.h>
#endif

extern "C" int32_t normalize_illumination_rgb_u8(
    const uint8_t* src,
    const uint8_t* bg_small,
    int32_t height,
    int32_t width,
    int32_t bg_h,
    int32_t bg_w,
    float target,
    uint8_t* dst
) {
    if (!src || !bg_small || !dst || height <= 0 || width <= 0 || bg_h <= 0 || bg_w <= 0) {
        return -1;
    }

    const float scale_x = static_cast<float>(bg_w) / static_cast<float>(width);
    const float scale_y = static_cast<float>(bg_h) / static_cast<float>(height);

    // Precompute horizontal bilinear interpolation indices and weights matching OpenCV INTER_LINEAR.
    std::vector<int32_t> x0(static_cast<size_t>(width));
    std::vector<int32_t> x1(static_cast<size_t>(width));
    std::vector<float> wx(static_cast<size_t>(width));
    const float max_bx = static_cast<float>(bg_w - 1);
    for (int32_t x = 0; x < width; ++x) {
        float fx = (static_cast<float>(x) + 0.5f) * scale_x - 0.5f;
        if (fx < 0.0f) fx = 0.0f;
        if (fx > max_bx) fx = max_bx;
        const int32_t ix0 = static_cast<int32_t>(std::floor(fx));
        const int32_t ix1 = std::min(ix0 + 1, bg_w - 1);
        x0[static_cast<size_t>(x)] = ix0;
        x1[static_cast<size_t>(x)] = ix1;
        wx[static_cast<size_t>(x)] = fx - static_cast<float>(ix0);
    }

    const float max_by = static_cast<float>(bg_h - 1);
    const int32_t row_stride = width * 3;
    const int32_t* x0_ptr = x0.data();
    const int32_t* x1_ptr = x1.data();
    const float* wx_ptr = wx.data();

    auto process_row = [=](int32_t y) {
        float fy = (static_cast<float>(y) + 0.5f) * scale_y - 0.5f;
        if (fy < 0.0f) fy = 0.0f;
        if (fy > max_by) fy = max_by;
        const int32_t iy0 = static_cast<int32_t>(std::floor(fy));
        const int32_t iy1 = std::min(iy0 + 1, bg_h - 1);
        const float wy = fy - static_cast<float>(iy0);
        const float wy0 = 1.0f - wy;

        const uint8_t* bg_row0 = bg_small + static_cast<size_t>(iy0) * static_cast<size_t>(bg_w);
        const uint8_t* bg_row1 = bg_small + static_cast<size_t>(iy1) * static_cast<size_t>(bg_w);
        const uint8_t* srow = src + static_cast<size_t>(y) * static_cast<size_t>(row_stride);
        uint8_t* drow = dst + static_cast<size_t>(y) * static_cast<size_t>(row_stride);

        for (int32_t x = 0; x < width; ++x) {
            const int32_t ix0 = x0_ptr[x];
            const int32_t ix1 = x1_ptr[x];
            const float wx1 = wx_ptr[x];
            const float wx0 = 1.0f - wx1;

            const float top = static_cast<float>(bg_row0[ix0]) * wx0 + static_cast<float>(bg_row0[ix1]) * wx1;
            const float bot = static_cast<float>(bg_row1[ix0]) * wx0 + static_cast<float>(bg_row1[ix1]) * wx1;
            float bg = top * wy0 + bot * wy;
            if (bg < 16.0f) bg = 16.0f;
            const float gain = target / bg;

            const int32_t off = x * 3;
            const float r = static_cast<float>(srow[off]) * gain + 0.5f;
            const float g = static_cast<float>(srow[off + 1]) * gain + 0.5f;
            const float b = static_cast<float>(srow[off + 2]) * gain + 0.5f;
            drow[off] = static_cast<uint8_t>(std::min(255.0f, std::max(0.0f, r)));
            drow[off + 1] = static_cast<uint8_t>(std::min(255.0f, std::max(0.0f, g)));
            drow[off + 2] = static_cast<uint8_t>(std::min(255.0f, std::max(0.0f, b)));
        }
    };

#ifdef __APPLE__
    dispatch_apply(static_cast<size_t>(height), DISPATCH_APPLY_AUTO, ^(size_t y_idx) {
        process_row(static_cast<int32_t>(y_idx));
    });
#else
    for (int32_t y = 0; y < height; ++y) {
        process_row(y);
    }
#endif
    return 0;
}
