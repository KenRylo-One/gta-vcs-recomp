// The window surface handshake on Android (docs/ANDROID.md "Speed and memory"): VCSActivity's surfaceDestroyed waits
// until the renderer let go of the window's surface (its Vulkan swapchain kept the window busy otherwise: a Mali
// driver's VK_ERROR_NATIVE_WINDOW_IN_USE_KHR, once a lost device). The state alone, header-only, so VCS_SELFTEST checks
// it on every platform (checkSurfaceHandshake); platform_sdl3.cpp's JNI functions and the presenter use one instance.
#pragma once

#include <atomic>
#include <chrono>
#include <condition_variable>
#include <cstdint>
#include <mutex>

namespace platform
{
    class SurfaceHandshake
    {
    public:
        // Android's UI thread: the surface is going - the request's number; surfaces are refused until back()
        uint32_t going()
        {
            m_away.store(true, std::memory_order_release);
            return m_requests.fetch_add(1, std::memory_order_acq_rel) + 1;
        }

        // ... and waits until the renderer answered `request`, at most `timeout`: true when it did
        bool wait(uint32_t request, std::chrono::milliseconds timeout)
        {
            std::unique_lock<std::mutex> lock(m_mutex);
            return m_cv.wait_for(lock, timeout, [&] { return m_released >= request; });
        }

        // Android gave the window again (after SDL took it in surfaceChanged)
        void back() { m_away.store(false, std::memory_order_release); }

        bool away() const { return m_away.load(std::memory_order_acquire); }
        uint32_t requests() const { return m_requests.load(std::memory_order_acquire); }

        // the renderer holds nothing of the window after `request` (an older answer never satisfies a newer request)
        void released(uint32_t request)
        {
            {
                std::lock_guard<std::mutex> lock(m_mutex);
                if (request > m_released)
                    m_released = request;
            }
            m_cv.notify_all();
        }

    private:
        std::atomic<bool> m_away{false};
        std::atomic<uint32_t> m_requests{0};
        uint32_t m_released = 0; // under m_mutex
        std::mutex m_mutex;
        std::condition_variable m_cv;
    };
}
