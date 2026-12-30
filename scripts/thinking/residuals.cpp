// The mean residual of given stretches of text after every layer of a GGUF model, on the CPU.
//
//   residuals MODEL.gguf TEXTS OUT THREADS MAX_TOKENS
//
// TEXTS is a sequence of "BYTES SPANS\n", SPANS lines "START END\n" (byte offsets), and the text.
// OUT is int32 layers, int32 width, then for every text and span: int32 tokens, layers*width
// floats. The last layer is not written: llama.cpp drops rows there. A span beyond MAX_TOKENS has
// 0 tokens. llama.cpp's own cvector-generator looks for "l_out", which Qwen4 does not have: its
// residual is "l_last", with four streams, of which this takes the mean.
#include "ggml-backend.h"
#include "ggml.h"
#include "llama.h"

#include <algorithm>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <memory>
#include <string>
#include <vector>

struct span { size_t start, end; int first = 0, last = 0; };  // tokens [first, last)

struct collector {
    int width = 0, layers = 0;
    std::vector<int> seen;             // rows read so far, per layer
    std::vector<span> spans;
    std::vector<double> sums;          // [span][layer][width]
    std::vector<float> rows;
    std::string error;
};

static int layer_of(const char * name) {
    for (const char * prefix : { "l_last-", "l_out-" }) {
        if (strncmp(name, prefix, strlen(prefix)) == 0) {
            char * end = nullptr;
            const long layer = strtol(name + strlen(prefix), &end, 10);
            return *end ? -1 : int(layer);  // "l_last-6 (reshaped)" is a view, not the residual
        }
    }
    return -1;
}

static bool on_tensor(ggml_tensor * t, bool ask, void * data) {
    auto & c = *static_cast<collector *>(data);
    const int layer = layer_of(t->name);
    if (layer < 0 || layer >= c.layers) {
        return !ask;
    }
    if (ask) {
        return true;
    }
    const bool    many    = strncmp(t->name, "l_last-", 7) == 0;  // [width, streams, tokens]
    const int64_t streams = many ? t->ne[1] : 1;
    const int64_t n       = many ? t->ne[2] : t->ne[1];
    if (t->type != GGML_TYPE_F32 || t->ne[0] != c.width || !ggml_is_contiguous(t)) {
        c.error = std::string("unexpected shape or type of ") + t->name;
        return false;
    }
    c.rows.resize(ggml_nelements(t));
    ggml_backend_tensor_get(t, c.rows.data(), 0, ggml_nbytes(t));
    int & at = c.seen[layer];
    for (size_t s = 0; s < c.spans.size(); s++) {
        double * sum = &c.sums[(s * c.layers + layer) * c.width];
        const int first = std::max(c.spans[s].first, at), last = std::min<int>(c.spans[s].last, at + n);
        for (int row = first; row < last; row++) {
            const float * h = &c.rows[(row - at) * streams * c.width];
            for (int64_t k = 0; k < streams * c.width; k++) {
                sum[k % c.width] += h[k] / streams;
            }
        }
    }
    at += n;
    return true;
}

static int fail(const std::string & why) {
    fprintf(stderr, "residuals: %s\n", why.c_str());
    return 1;
}

int main(int argc, char ** argv) {
    if (argc != 6) {
        return fail("usage: residuals MODEL.gguf TEXTS OUT THREADS MAX_TOKENS");
    }
    const int threads = atoi(argv[4]), max_tokens = atoi(argv[5]);
    if (threads < 1 || max_tokens < 1) {
        return fail("THREADS and MAX_TOKENS must be positive");
    }
    std::ifstream in(argv[2], std::ios::binary);
    std::ofstream out(argv[3], std::ios::binary);
    if (!in || !out) {
        return fail("cannot open TEXTS or OUT");
    }
    llama_backend_init();
    auto mp = llama_model_default_params();
    mp.n_gpu_layers = 0;
    std::unique_ptr<llama_model, void (*)(llama_model *)> model(llama_model_load_from_file(argv[1], mp), llama_model_free);
    if (!model) {
        return fail("cannot load the model");
    }
    const llama_vocab * vocab = llama_model_get_vocab(model.get());

    collector c;
    c.width  = llama_model_n_embd(model.get());
    c.layers = llama_model_n_layer(model.get()) - 1;
    auto cp = llama_context_default_params();
    cp.n_ctx = cp.n_batch = max_tokens;
    cp.n_ubatch = std::min(512, max_tokens);
    cp.n_threads = cp.n_threads_batch = threads;
    cp.offload_kqv = cp.op_offload = false;
    cp.cb_eval = on_tensor;
    cp.cb_eval_user_data = &c;
    std::unique_ptr<llama_context, void (*)(llama_context *)> ctx(llama_init_from_model(model.get(), cp), llama_free);
    if (!ctx) {
        return fail("cannot make a context");
    }
    std::unique_ptr<llama_batch_ext, void (*)(llama_batch_ext *)> batch(llama_batch_ext_init(ctx.get()), llama_batch_ext_free);
    const int32_t head[2] = { c.layers, c.width };
    out.write(reinterpret_cast<const char *>(head), sizeof(head));

    size_t bytes, count;
    for (int text_no = 1; in >> bytes >> count; text_no++) {
        c.spans.assign(count, {});
        for (auto & s : c.spans) {
            in >> s.start >> s.end;
        }
        in.ignore(1);
        std::string text(bytes, '\0');
        if (!in.read(text.data(), bytes)) {
            return fail("TEXTS ends early");
        }
        std::vector<llama_token> ids(bytes + 8);
        const int n = llama_tokenize(vocab, text.data(), bytes, ids.data(), ids.size(), false, false);
        if (n <= 0) {
            return fail("cannot tokenize a text");
        }
        ids.resize(n);
        size_t at = 0;
        std::vector<size_t> ends;
        std::string piece(256, '\0');
        for (llama_token id : ids) {
            const int size = llama_token_to_piece(vocab, id, piece.data(), piece.size(), 0, true);
            if (size < 0 || text.compare(at, size, piece, 0, size) != 0) {
                return fail("the tokens do not spell the text");
            }
            ends.push_back(at += size);
        }
        if (at != bytes) {
            return fail("the tokens do not cover the text");
        }
        const int tokens = std::min(n, max_tokens);
        for (auto & s : c.spans) {
            // the tokens that share a byte with the span
            s.first = std::upper_bound(ends.begin(), ends.end(), s.start) - ends.begin();
            s.last  = std::lower_bound(ends.begin(), ends.end(), s.end) - ends.begin() + 1;
            s.last  = std::min(s.last, tokens);
            s.first = std::min(s.first, s.last);
        }
        c.seen.assign(c.layers, 0);
        c.sums.assign(count * c.layers * c.width, 0.0);
        llama_memory_clear(llama_get_memory(ctx.get()), true);
        llama_batch_ext_clear(batch.get());
        for (int i = 0; i < tokens; i++) {
            const int32_t row = llama_batch_ext_add_token(batch.get(), 0, ids[i]);
            const llama_pos pos = i;
            if (row != i || !llama_batch_ext_set_pos(batch.get(), row, &pos)) {
                return fail("cannot fill the batch");
            }
        }
        llama_batch_ext_set_output_logits(batch.get(), tokens - 1, true);
        const int status = llama_process(ctx.get(), LLAMA_PROCESS_TYPE_DECODE, batch.get());
        if (!c.error.empty()) {
            return fail(c.error);
        }
        if (status != 0) {
            return fail("llama_process returned " + std::to_string(status));
        }
        for (int seen : c.seen) {
            if (seen != tokens) {
                return fail("a layer gave " + std::to_string(seen) + " of " + std::to_string(tokens) + " rows");
            }
        }
        std::vector<float> mean(size_t(c.layers) * c.width);
        for (size_t s = 0; s < count; s++) {
            const int32_t size = c.spans[s].last - c.spans[s].first;
            for (size_t k = 0; k < mean.size(); k++) {
                mean[k] = float(c.sums[s * mean.size() + k] / std::max(size, 1));
            }
            out.write(reinterpret_cast<const char *>(&size), sizeof(size));
            out.write(reinterpret_cast<const char *>(mean.data()), mean.size() * sizeof(float));
        }
        out.flush();
        fprintf(stderr, "[%d] %d tokens\n", text_no, tokens);
    }
    return out ? 0 : fail("cannot write OUT");
}
