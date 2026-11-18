// See mpeg2_decoder.h. The call sequence is libmpeg2's own fuzzer's (fuzzer/mpeg2_dec_fuzzer.cpp) and test decoder's:
// memory records, init, the header to learn the size, then pictures into our 4:2:0 buffers, and a flush at the end.
#include "mpeg2/mpeg2_decoder.h"

#include <algorithm>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <vector>

#include "iv_datatypedef.h"
#include "iv.h"
#include "ivd.h"
#include "impeg2d.h"

namespace vcs::mpeg2
{
    namespace
    {
        constexpr uint32_t kMaxWidth = 1920, kMaxHeight = 1088; // the movies are 512x448

        class Libmpeg2 final : public Decoder
        {
        public:
            ~Libmpeg2() override
            {
                // the decoder's own clean-up after a good init (its documented sequence), then the records' memory from our
                // own table - a failed init has no decoder to ask (it leaked then)
                if (m_ready)
                {
                    iv_retrieve_mem_rec_ip_t ip{};
                    iv_retrieve_mem_rec_op_t op{};
                    ip.pv_mem_rec_location = m_records;
                    ip.e_cmd = IV_CMD_RETRIEVE_MEMREC;
                    ip.u4_size = sizeof(ip);
                    op.u4_size = sizeof(op);
                    impeg2d_api_function(m_codec, &ip, &op);
                }
                if (m_records)
                    for (UWORD32 i = 0; i < m_recordCount; ++i)
                        std::free(m_records[i].pv_base);
                std::free(m_records);
                for (UWORD8 *b : m_planes)
                    std::free(b);
            }

            bool init()
            {
                iv_num_mem_rec_ip_t countIp{};
                iv_num_mem_rec_op_t countOp{};
                countIp.u4_size = sizeof(countIp);
                countOp.u4_size = sizeof(countOp);
                countIp.e_cmd = IV_CMD_GET_NUM_MEM_REC;
                if (impeg2d_api_function(nullptr, &countIp, &countOp) != IV_SUCCESS)
                    return fail("memory record count");
                m_records = static_cast<iv_mem_rec_t *>(std::calloc(countOp.u4_num_mem_rec, sizeof(iv_mem_rec_t)));
                if (!m_records)
                    return fail("memory records");
                for (UWORD32 i = 0; i < countOp.u4_num_mem_rec; ++i)
                    m_records[i].u4_size = sizeof(iv_mem_rec_t);
                impeg2d_fill_mem_rec_ip_t fillIp{};
                impeg2d_fill_mem_rec_op_t fillOp{};
                fillIp.s_ivd_fill_mem_rec_ip_t.e_cmd = IV_CMD_FILL_NUM_MEM_REC;
                fillIp.s_ivd_fill_mem_rec_ip_t.pv_mem_rec_location = m_records;
                fillIp.s_ivd_fill_mem_rec_ip_t.u4_max_frm_wd = kMaxWidth;
                fillIp.s_ivd_fill_mem_rec_ip_t.u4_max_frm_ht = kMaxHeight;
                fillIp.u4_share_disp_buf = 0;
                fillIp.u4_deinterlace = 0; // the movies are progressive; the PC's FFmpeg does not deinterlace either
                fillIp.u4_keep_threads_active = 0;
                fillIp.e_output_format = IV_YUV_420P;
                fillIp.s_ivd_fill_mem_rec_ip_t.u4_size = sizeof(fillIp);
                fillOp.s_ivd_fill_mem_rec_op_t.u4_size = sizeof(fillOp);
                if (impeg2d_api_function(nullptr, &fillIp, &fillOp) != IV_SUCCESS)
                    return fail("memory record sizes");
                const UWORD32 count = std::min(fillOp.s_ivd_fill_mem_rec_op_t.u4_num_mem_rec_filled, countOp.u4_num_mem_rec);
                m_recordCount = count; // calloc made every pv_base null: the destructor frees what was allocated
                for (UWORD32 i = 0; i < count; ++i)
                {
                    const size_t align = std::max<size_t>(m_records[i].u4_mem_alignment, sizeof(void *));
                    if (posix_memalign(&m_records[i].pv_base, align, m_records[i].u4_mem_size) != 0 || !m_records[i].pv_base)
                        return fail("memory");
                }
                m_codec = static_cast<iv_obj_t *>(m_records[0].pv_base);
                m_codec->pv_fxns = reinterpret_cast<void *>(&impeg2d_api_function);
                m_codec->u4_size = sizeof(iv_obj_t);
                impeg2d_init_ip_t initIp{};
                impeg2d_init_op_t initOp{};
                initIp.s_ivd_init_ip_t.e_cmd = static_cast<IVD_API_COMMAND_TYPE_T>(IV_CMD_INIT);
                initIp.s_ivd_init_ip_t.pv_mem_rec_location = m_records;
                initIp.s_ivd_init_ip_t.u4_frm_max_wd = kMaxWidth;
                initIp.s_ivd_init_ip_t.u4_frm_max_ht = kMaxHeight;
                initIp.u4_share_disp_buf = 0;
                initIp.u4_deinterlace = 0;
                initIp.u4_keep_threads_active = 0;
                initIp.s_ivd_init_ip_t.u4_num_mem_rec = count;
                initIp.s_ivd_init_ip_t.e_output_format = IV_YUV_420P;
                initIp.s_ivd_init_ip_t.u4_size = sizeof(initIp);
                initOp.s_ivd_init_op_t.u4_size = sizeof(initOp);
                if (impeg2d_api_function(m_codec, &initIp, &initOp) != IV_SUCCESS)
                    return fail("init");
                m_ready = true;
                impeg2d_ctl_set_processor_ip_t cpuIp{};
                impeg2d_ctl_set_processor_op_t cpuOp{};
                cpuIp.e_cmd = IVD_CMD_VIDEO_CTL;
                cpuIp.e_sub_cmd = static_cast<IVD_CONTROL_API_COMMAND_TYPE_T>(IMPEG2D_CMD_CTL_SET_PROCESSOR);
                cpuIp.u4_arch = ARCH_ARMV8_GENERIC;
                cpuIp.u4_soc = SOC_GENERIC;
                cpuIp.u4_size = sizeof(cpuIp);
                cpuOp.u4_size = sizeof(cpuOp);
                impeg2d_api_function(m_codec, &cpuIp, &cpuOp);
                impeg2d_ctl_set_num_cores_ip_t coresIp{};
                impeg2d_ctl_set_num_cores_op_t coresOp{};
                coresIp.e_cmd = IVD_CMD_VIDEO_CTL;
                coresIp.e_sub_cmd = static_cast<IVD_CONTROL_API_COMMAND_TYPE_T>(IMPEG2D_CMD_CTL_SET_NUM_CORES);
                coresIp.u4_num_cores = 1; // 512x448 at 30 fps: one core is plenty, and the game's threads keep theirs
                coresIp.u4_size = sizeof(coresIp);
                coresOp.u4_size = sizeof(coresOp);
                impeg2d_api_function(m_codec, &coresIp, &coresOp);
                return setMode(IVD_DECODE_HEADER);
            }

            size_t decode(const uint8_t *data, size_t bytes, Picture &out, bool &got) override
            {
                got = false;
                if (!m_width) // the header first: the size, then pictures
                {
                    const DecodeResult r = call(data, bytes, false);
                    if (r.width && r.height)
                    {
                        m_width = std::min<UWORD32>(r.width, kMaxWidth);
                        m_height = std::min<UWORD32>(r.height, kMaxHeight);
                        if (!allocPlanes() || !setMode(IVD_DECODE_FRAME))
                            return 0;
                    }
                    return r.consumed;
                }
                const DecodeResult r = call(data, bytes, true);
                if (r.picture)
                {
                    out = m_picture;
                    got = true;
                }
                return r.consumed;
            }

            bool drain(Picture &out) override
            {
                if (!m_flushed)
                {
                    ivd_ctl_flush_ip_t ip{};
                    ivd_ctl_flush_op_t op{};
                    ip.e_cmd = IVD_CMD_VIDEO_CTL;
                    ip.e_sub_cmd = IVD_CMD_CTL_FLUSH;
                    ip.u4_size = sizeof(ip);
                    op.u4_size = sizeof(op);
                    impeg2d_api_function(m_codec, &ip, &op);
                    m_flushed = true;
                }
                if (!m_width)
                    return false;
                const DecodeResult r = call(nullptr, 0, true);
                if (!r.picture)
                    return false;
                out = m_picture;
                return true;
            }

        private:
            struct DecodeResult
            {
                size_t consumed = 0;
                UWORD32 width = 0, height = 0;
                bool picture = false;
            };

            DecodeResult call(const uint8_t *data, size_t bytes, bool withBuffers)
            {
                ivd_video_decode_ip_t ip{};
                ivd_video_decode_op_t op{};
                ip.e_cmd = IVD_CMD_VIDEO_DECODE;
                ip.u4_ts = m_ts++;
                ip.pv_stream_buffer = const_cast<uint8_t *>(data);
                ip.u4_num_Bytes = static_cast<UWORD32>(bytes);
                ip.u4_size = sizeof(ip);
                if (withBuffers)
                    ip.s_out_buffer = m_out;
                op.u4_size = sizeof(op);
                impeg2d_api_function(m_codec, &ip, &op);
                DecodeResult r;
                r.consumed = std::min<size_t>(op.u4_num_bytes_consumed, bytes);
                r.width = op.u4_pic_wd;
                r.height = op.u4_pic_ht;
                if (withBuffers && op.u4_output_present)
                {
                    const iv_yuv_buf_t &b = op.s_disp_frm_buf;
                    m_picture.y = static_cast<const uint8_t *>(b.pv_y_buf);
                    m_picture.u = static_cast<const uint8_t *>(b.pv_u_buf);
                    m_picture.v = static_cast<const uint8_t *>(b.pv_v_buf);
                    m_picture.yStride = b.u4_y_strd;
                    m_picture.uvStride = b.u4_u_strd;
                    m_picture.width = b.u4_y_wd;
                    m_picture.height = b.u4_y_ht;
                    r.picture = m_picture.y && m_picture.u && m_picture.v && m_picture.width && m_picture.height;
                }
                return r;
            }

            bool setMode(IVD_VIDEO_DECODE_MODE_T mode)
            {
                ivd_ctl_set_config_ip_t ip{};
                ivd_ctl_set_config_op_t op{};
                ip.u4_disp_wd = 0; // the picture's own width as the stride
                ip.e_frm_skip_mode = IVD_SKIP_NONE;
                ip.e_frm_out_mode = IVD_DISPLAY_FRAME_OUT;
                ip.e_vid_dec_mode = mode;
                ip.e_cmd = IVD_CMD_VIDEO_CTL;
                ip.e_sub_cmd = IVD_CMD_CTL_SETPARAMS;
                ip.u4_size = sizeof(ip);
                op.u4_size = sizeof(op);
                if (impeg2d_api_function(m_codec, &ip, &op) != IV_SUCCESS)
                    return fail("settings");
                return true;
            }

            bool allocPlanes()
            {
                // by the stride the decoder writes with: the width rounded up to 16 (a width that is no multiple of 16
                // failed its buffer check with planes sized by the width), the height likewise
                const size_t w = (m_width + 15u) & ~15u, h = (m_height + 15u) & ~15u;
                const size_t sizes[3] = {w * h, w * h / 4u, w * h / 4u};
                m_out = {};
                m_out.u4_num_bufs = 3;
                for (int i = 0; i < 3; ++i)
                {
                    void *b = nullptr;
                    if (posix_memalign(&b, 16, sizes[i]) != 0 || !b)
                        return fail("picture buffers");
                    m_planes.push_back(static_cast<UWORD8 *>(b));
                    m_out.pu1_bufs[i] = static_cast<UWORD8 *>(b);
                    m_out.u4_min_out_buf_size[i] = static_cast<UWORD32>(sizes[i]);
                }
                return true;
            }

            static bool fail(const char *what)
            {
                std::fprintf(stderr, "[movie] libmpeg2: %s failed\n", what);
                return false;
            }

            iv_obj_t *m_codec = nullptr;
            iv_mem_rec_t *m_records = nullptr;
            UWORD32 m_recordCount = 0;
            bool m_ready = false; // init succeeded
            ivd_out_bufdesc_t m_out{};
            std::vector<UWORD8 *> m_planes;
            UWORD32 m_width = 0, m_height = 0, m_ts = 0;
            bool m_flushed = false;
            Picture m_picture;
        };
    }

    std::unique_ptr<Decoder> Decoder::create()
    {
        auto d = std::make_unique<Libmpeg2>();
        if (!d->init())
            return nullptr;
        return d;
    }
}
