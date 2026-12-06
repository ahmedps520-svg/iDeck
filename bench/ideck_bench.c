/*
 * ideck-bench — CPU and memory micro-benchmarks for the iDeck guest.
 *
 * Runs inside the Linux guest (where it measures the emulated CPU: TCG JIT
 * or interpreter) and natively on hosts for a baseline. Every result is a
 * measurement taken on the machine the binary runs on; nothing is modelled.
 *
 *   ideck-bench [--json] [--quick] [--threads N] [--only kernel]
 *
 * Benchmarks
 *   int_single     integer mix (xorshift + multiply + branches), Mops/s
 *   fp_single      double-precision dense matmul, MFLOP/s
 *   int_multi      int_single on N threads, aggregate Mops/s + scaling
 *   mem_bandwidth  memcpy over a 64 MiB buffer, MB/s
 *   mem_read       streaming 64-bit reads, MB/s
 *   mem_latency    dependent loads through a random cycle, ns/load
 *   syscall        getppid() round trip, ns/call
 *   pipe_rw        write + read of 4 KiB through a pipe, ns/round
 *   page_fault     first touch of fresh anonymous memory, ns/page
 *   ctx_switch     pipe ping-pong between two processes on one CPU, ns/switch
 *   wake_other_cpu the same between two CPUs (each wake crosses CPUs)
 *   user_va_bits   48 or 52: the address size the kernel runs with
 *   ipc            independent adds per second (instruction throughput)
 *   jit_translate  cold vs warm execution of freshly written code, us/block
 */
#define _GNU_SOURCE
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <math.h>
#if defined(__aarch64__) && defined(__ARM_NEON)
#include <arm_neon.h>
#endif

#if defined(_WIN32)
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#else
#include <pthread.h>
#include <sys/mman.h>
#include <time.h>
#include <unistd.h>
#if defined(__linux__)
#include <sched.h>
#include <sys/syscall.h>
#include <sys/wait.h>
#endif
#endif

/* ---- platform shims --------------------------------------------------- */

static double now_s(void) {
#if defined(_WIN32)
    static LARGE_INTEGER freq;
    LARGE_INTEGER c;
    if (!freq.QuadPart) QueryPerformanceFrequency(&freq);
    QueryPerformanceCounter(&c);
    return (double)c.QuadPart / (double)freq.QuadPart;
#else
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (double)ts.tv_sec + (double)ts.tv_nsec * 1e-9;
#endif
}

static int cpu_count(void) {
#if defined(_WIN32)
    SYSTEM_INFO si;
    GetSystemInfo(&si);
    return (int)si.dwNumberOfProcessors;
#else
    long n = sysconf(_SC_NPROCESSORS_ONLN);
    return n > 0 ? (int)n : 1;
#endif
}

typedef void* (*thread_fn)(void*);

#if defined(_WIN32)
typedef struct {
    thread_fn fn;
    void* arg;
} win_thunk;
static DWORD WINAPI win_entry(LPVOID p) {
    win_thunk* t = (win_thunk*)p;
    t->fn(t->arg);
    return 0;
}
#endif

static void run_threads(int n, thread_fn fn, void** args) {
#if defined(_WIN32)
    HANDLE h[64];
    win_thunk th[64];
    for (int i = 0; i < n; ++i) {
        th[i].fn = fn;
        th[i].arg = args[i];
        h[i] = CreateThread(NULL, 0, win_entry, &th[i], 0, NULL);
    }
    WaitForMultipleObjects((DWORD)n, h, TRUE, INFINITE);
    for (int i = 0; i < n; ++i) CloseHandle(h[i]);
#else
    pthread_t t[64];
    for (int i = 0; i < n; ++i) pthread_create(&t[i], NULL, fn, args[i]);
    for (int i = 0; i < n; ++i) pthread_join(t[i], NULL);
#endif
}

/* Defeats dead-code elimination without adding work to the measured loop. */
static volatile uint64_t g_sink;

/* ---- results ----------------------------------------------------------- */

typedef struct {
    const char* name;
    const char* unit;
    double value;
    double seconds;
    char note[96];
    int ok;
} result;

static result g_results[24];
static int g_nresults;

static result* add_result(const char* name, const char* unit) {
    result* r = &g_results[g_nresults++];
    memset(r, 0, sizeof(*r));
    r->name = name;
    r->unit = unit;
    return r;
}

/* ---- integer ----------------------------------------------------------- */

static uint64_t int_kernel(uint64_t iters, uint64_t seed) {
    uint64_t x = seed | 1, acc = 0;
    for (uint64_t i = 0; i < iters; ++i) {
        x ^= x << 13;
        x ^= x >> 7;
        x ^= x << 17;
        uint64_t m = x * 0x9E3779B97F4A7C15ull;
        if (m & 1) acc += m >> 3;
        else acc ^= m << 1;
        acc = (acc << 5) | (acc >> 59);
    }
    return acc;
}
/* One iteration is ~12 integer operations. */
#define INT_OPS_PER_ITER 12.0

static void bench_int_single(uint64_t iters) {
    result* r = add_result("int_single", "Mops/s");
    double t0 = now_s();
    g_sink = int_kernel(iters, 42);
    double dt = now_s() - t0;
    r->seconds = dt;
    r->value = (double)iters * INT_OPS_PER_ITER / dt / 1e6;
    r->ok = 1;
}

typedef struct {
    uint64_t iters;
    uint64_t seed;
    uint64_t out;
} int_job;

static void* int_thread(void* p) {
    int_job* j = (int_job*)p;
    j->out = int_kernel(j->iters, j->seed);
    return NULL;
}

static void bench_int_multi(uint64_t iters, int threads, double single_mops) {
    result* r = add_result("int_multi", "Mops/s");
    if (threads > 64) threads = 64;
    int_job jobs[64];
    void* args[64];
    for (int i = 0; i < threads; ++i) {
        jobs[i].iters = iters;
        jobs[i].seed = (uint64_t)i * 7919 + 1;
        args[i] = &jobs[i];
    }
    double t0 = now_s();
    run_threads(threads, int_thread, args);
    double dt = now_s() - t0;
    uint64_t s = 0;
    for (int i = 0; i < threads; ++i) s ^= jobs[i].out;
    g_sink = s;
    r->seconds = dt;
    r->value = (double)iters * threads * INT_OPS_PER_ITER / dt / 1e6;
    snprintf(r->note, sizeof(r->note), "%d threads, scaling %.2fx of single", threads,
             single_mops > 0 ? r->value / single_mops : 0.0);
    r->ok = 1;
}

/* ---- floating point ---------------------------------------------------- */

static void bench_fp_single(int n) {
    result* r = add_result("fp_single", "MFLOP/s");
    double* a = (double*)malloc(sizeof(double) * (size_t)n * (size_t)n);
    double* b = (double*)malloc(sizeof(double) * (size_t)n * (size_t)n);
    double* c = (double*)calloc((size_t)n * (size_t)n, sizeof(double));
    if (!a || !b || !c) {
        snprintf(r->note, sizeof(r->note), "allocation failed");
        free(a); free(b); free(c);
        return;
    }
    for (int i = 0; i < n * n; ++i) {
        a[i] = (double)(i % 17) * 0.25;
        b[i] = (double)(i % 13) * 0.5;
    }
    double t0 = now_s();
    for (int i = 0; i < n; ++i)
        for (int k = 0; k < n; ++k) {
            double aik = a[i * n + k];
            for (int j = 0; j < n; ++j) c[i * n + j] += aik * b[k * n + j];
        }
    double dt = now_s() - t0;
    double check = 0;
    for (int i = 0; i < n * n; i += n + 1) check += c[i];
    g_sink = (uint64_t)check;
    r->seconds = dt;
    r->value = 2.0 * n * (double)n * n / dt / 1e6;
    snprintf(r->note, sizeof(r->note), "%dx%d matmul", n, n);
    r->ok = 1;
    free(a); free(b); free(c);
}

/* Scalar double arithmetic as game code does it: differences, a square
   root and a division per pair of bodies (subtract, multiply, add, fsqrt,
   fdiv), then the position update. */
static void bench_fp_scalar(int steps) {
    result* r = add_result("fp_scalar", "Mpairs/s");
    enum { N = 8 };
    double px[N], py[N], pz[N], vx[N], vy[N], vz[N], m[N];
    for (int i = 0; i < N; ++i) {
        px[i] = (double)i * 1.5 + 0.25;
        py[i] = (double)(i * i) * 0.125 - 1.0;
        pz[i] = (double)(N - i) * 0.75;
        vx[i] = vy[i] = vz[i] = 0.0;
        m[i] = 1.0 + (double)i * 0.1;
    }
    const double dt = 1e-3;
    double t0 = now_s();
    for (int s = 0; s < steps; ++s) {
        for (int i = 0; i < N; ++i) {
            double ax = 0, ay = 0, az = 0;
            for (int j = 0; j < N; ++j) {
                if (i == j) continue;
                double dx = px[j] - px[i], dy = py[j] - py[i], dz = pz[j] - pz[i];
                double d2 = dx * dx + dy * dy + dz * dz + 1e-9;
                double inv = m[j] / (d2 * sqrt(d2));
                ax += dx * inv;
                ay += dy * inv;
                az += dz * inv;
            }
            vx[i] += ax * dt;
            vy[i] += ay * dt;
            vz[i] += az * dt;
        }
        for (int i = 0; i < N; ++i) {
            px[i] += vx[i] * dt;
            py[i] += vy[i] * dt;
            pz[i] += vz[i] * dt;
        }
    }
    double el = now_s() - t0;
    double check = 0;
    for (int i = 0; i < N; ++i) check += px[i] + py[i] + pz[i];
    g_sink = (uint64_t)(check * 1e6);
    r->seconds = el;
    r->value = (double)steps * N * (N - 1) / el / 1e6;
    snprintf(r->note, sizeof(r->note), "%d-body, %d steps, check %.6f", N, steps, check);
    r->ok = 1;
}

/* Single-precision vector arithmetic (NEON on AArch64): y += a*x and a
   dot product over arrays that fit the L1 cache. */
static void bench_fp_vector(int reps) {
    result* r = add_result("fp_vector", "Melem/s");
    enum { N = 4096 };
    static float x[N], y[N];
    for (int i = 0; i < N; ++i) {
        x[i] = (float)(i % 97) * 0.03125f - 1.0f;
        y[i] = (float)(i % 61) * 0.015625f;
    }
    float dot = 0;
    double t0 = now_s();
    for (int k = 0; k < reps; ++k) {
        float a = 1.0f / (float)(k % 7 + 2);
#if defined(__aarch64__) && defined(__ARM_NEON)
        float32x4_t va = vdupq_n_f32(a), acc = vdupq_n_f32(0);
        for (int i = 0; i < N; i += 4) {
            float32x4_t vx = vld1q_f32(x + i);
            float32x4_t vy = vfmaq_f32(vld1q_f32(y + i), va, vx);
            vy = vmulq_f32(vy, vdupq_n_f32(0.999f));
            vst1q_f32(y + i, vy);
            acc = vaddq_f32(acc, vmulq_f32(vy, vx));
        }
        dot += vaddvq_f32(acc);
#else
        float acc = 0;
        for (int i = 0; i < N; ++i) {
            y[i] = (y[i] + a * x[i]) * 0.999f;
            acc += y[i] * x[i];
        }
        dot += acc;
#endif
    }
    double el = now_s() - t0;
    g_sink = (uint64_t)(dot * 1000.0f);
    r->seconds = el;
    r->value = (double)reps * N / el / 1e6;
    snprintf(r->note, sizeof(r->note), "saxpy + dot, %d floats x %d, check %.3f", N, reps, (double)dot);
    r->ok = 1;
}

/* Conversions and compares: integer to double, a compare-and-branch per
   iteration, and double to integer (an escape-time fractal). */
static void bench_fp_convert(int size, int max_iter) {
    result* r = add_result("fp_convert", "Miter/s");
    uint64_t iters = 0, sum = 0;
    double t0 = now_s();
    for (int py = 0; py < size; ++py) {
        double cy = (double)py * (2.4 / (double)size) - 1.2;
        for (int px = 0; px < size; ++px) {
            double cx = (double)px * (3.0 / (double)size) - 2.1;
            double zx = 0, zy = 0;
            int it = 0;
            while (it < max_iter && zx * zx + zy * zy < 4.0) {
                double t = zx * zx - zy * zy + cx;
                zy = 2.0 * zx * zy + cy;
                zx = t;
                ++it;
            }
            iters += (uint64_t)it;
            sum += (uint64_t)(int64_t)(zx * 1000.0) & 0xff;
        }
    }
    double el = now_s() - t0;
    g_sink = sum;
    r->seconds = el;
    r->value = (double)iters / el / 1e6;
    snprintf(r->note, sizeof(r->note), "%dx%d, max %d, check %llu", size, size, max_iter,
             (unsigned long long)(iters + sum));
    r->ok = 1;
}

/* ---- memory ------------------------------------------------------------ */

static void bench_memory(size_t bytes, int reps) {
    result* bw = add_result("mem_bandwidth", "MB/s");
    result* rd = add_result("mem_read", "MB/s");
    uint8_t* src = (uint8_t*)malloc(bytes);
    uint8_t* dst = (uint8_t*)malloc(bytes);
    if (!src || !dst) {
        snprintf(bw->note, sizeof(bw->note), "allocation failed");
        free(src); free(dst);
        return;
    }
    memset(src, 0x5A, bytes);
    memset(dst, 0, bytes); /* fault pages in before timing */
    double t0 = now_s();
    for (int i = 0; i < reps; ++i) {
        memcpy(dst, src, bytes);
        src[i & 4095] ^= (uint8_t)i;
    }
    double dt = now_s() - t0;
    g_sink = dst[bytes / 2];
    bw->seconds = dt;
    /* memcpy moves `bytes` in and `bytes` out per rep; report copy rate. */
    bw->value = (double)bytes * reps / dt / 1e6;
    snprintf(bw->note, sizeof(bw->note), "memcpy %zu MiB x%d", bytes >> 20, reps);
    bw->ok = 1;

    const uint64_t* p = (const uint64_t*)src;
    size_t words = bytes / 8;
    uint64_t s0 = 0, s1 = 0, s2 = 0, s3 = 0;
    t0 = now_s();
    for (int r = 0; r < reps; ++r)
        for (size_t i = 0; i + 4 <= words; i += 4) {
            s0 += p[i];
            s1 += p[i + 1];
            s2 += p[i + 2];
            s3 += p[i + 3];
        }
    dt = now_s() - t0;
    g_sink = s0 ^ s1 ^ s2 ^ s3;
    rd->seconds = dt;
    rd->value = (double)bytes * reps / dt / 1e6;
    rd->ok = 1;
    free(src);
    free(dst);
}

static void bench_latency(size_t bytes, uint64_t loads) {
    result* r = add_result("mem_latency", "ns/load");
    size_t n = bytes / sizeof(size_t);
    size_t* next = (size_t*)malloc(n * sizeof(size_t));
    size_t* order = (size_t*)malloc(n * sizeof(size_t));
    if (!next || !order) {
        snprintf(r->note, sizeof(r->note), "allocation failed");
        free(next); free(order);
        return;
    }
    /* Random single cycle (Sattolo) so hardware prefetchers cannot help. */
    for (size_t i = 0; i < n; ++i) order[i] = i;
    uint64_t x = 88172645463325252ull;
    for (size_t i = n - 1; i > 0; --i) {
        x ^= x << 13; x ^= x >> 7; x ^= x << 17;
        size_t j = (size_t)(x % i);
        size_t t = order[i]; order[i] = order[j]; order[j] = t;
    }
    for (size_t i = 0; i < n; ++i) next[order[i]] = order[(i + 1) % n];
    free(order);
    size_t cur = 0;
    for (size_t i = 0; i < n; ++i) cur = next[cur]; /* warm TLB/pages */
    double t0 = now_s();
    for (uint64_t i = 0; i < loads; ++i) cur = next[cur];
    double dt = now_s() - t0;
    g_sink = cur;
    r->seconds = dt;
    r->value = dt / (double)loads * 1e9;
    snprintf(r->note, sizeof(r->note), "random cycle over %zu MiB", bytes >> 20);
    r->ok = 1;
    free(next);
}

/* ---- system calls ------------------------------------------------------ */

static void bench_syscall(uint64_t calls) {
    result* r = add_result("syscall", "ns/call");
#if defined(__linux__)
    double t0 = now_s();
    uint64_t s = 0;
    for (uint64_t i = 0; i < calls; ++i) s += (uint64_t)syscall(SYS_getppid);
    double dt = now_s() - t0;
    g_sink = s;
    r->seconds = dt;
    r->value = dt / (double)calls * 1e9;
    snprintf(r->note, sizeof(r->note), "raw getppid()");
    r->ok = 1;
#else
    (void)calls;
    snprintf(r->note, sizeof(r->note), "not measured on this OS");
#endif
}

/* ---- kernel paths ---------------------------------------------------------
 * What Linux itself does for a program, which under emulation is emulated
 * code too. Kernel boot parameters (audit, stack-offset randomisation,
 * zeroing of allocations, usercopy checks, security modules, memory cgroup)
 * change these numbers and nothing in the benchmarks above.
 */

/* One process writes a block into a pipe and reads it back: two system calls
   that each copy the block between user and kernel memory and pass the
   kernel's file-permission checks, with no switch to another process. */
static void bench_pipe_rw(uint64_t rounds) {
    result* r = add_result("pipe_rw", "ns/round");
#if defined(__linux__)
    enum { BLOCK = 4096 };
    static char block[BLOCK];
    int p[2];
    if (pipe(p)) {
        snprintf(r->note, sizeof(r->note), "pipe failed");
        return;
    }
    memset(block, 0x5a, sizeof(block));
    double t0 = now_s();
    uint64_t done = 0;
    for (; done < rounds; ++done) {
        if (write(p[1], block, BLOCK) != BLOCK || read(p[0], block, BLOCK) != BLOCK) break;
    }
    double dt = now_s() - t0;
    close(p[0]);
    close(p[1]);
    g_sink = (uint64_t)block[0];
    if (done == 0) {
        snprintf(r->note, sizeof(r->note), "no round completed");
        return;
    }
    r->seconds = dt;
    r->value = dt / (double)done * 1e9;
    snprintf(r->note, sizeof(r->note), "write + read of %d bytes through a pipe", BLOCK);
    r->ok = 1;
#else
    (void)rounds;
    snprintf(r->note, sizeof(r->note), "not measured on this OS");
#endif
}

/* Fresh anonymous memory touched one page at a time: each touch is a page
   fault in which the kernel allocates, clears, accounts and maps a page.
   The mmap and munmap of the whole range are part of the time. */
static void bench_page_fault(size_t bytes, int reps) {
    result* r = add_result("page_fault", "ns/page");
#if defined(__linux__)
    const size_t page = (size_t)sysconf(_SC_PAGESIZE);
    uint64_t pages = 0;
    unsigned char sum = 0;
    double t0 = now_s();
    for (int i = 0; i < reps; ++i) {
        void* m = mmap(NULL, bytes, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
        if (m == MAP_FAILED) break;
        volatile unsigned char* b = (volatile unsigned char*)m;
        for (size_t off = 0; off < bytes; off += page, ++pages) b[off] = 1;
        sum += b[bytes - page];
        munmap(m, bytes);
    }
    double dt = now_s() - t0;
    g_sink = sum;
    if (pages == 0) {
        snprintf(r->note, sizeof(r->note), "mmap failed");
        return;
    }
    r->seconds = dt;
    r->value = dt / (double)pages * 1e9;
    snprintf(r->note, sizeof(r->note), "first touch of %zu MiB x%d, mmap and munmap included", bytes >> 20, reps);
    r->ok = 1;
#else
    (void)bytes;
    (void)reps;
    snprintf(r->note, sizeof(r->note), "not measured on this OS");
#endif
}

/* The address size the kernel runs with. An arm64 kernel built for 52-bit
   addresses uses them when the CPU has them (QEMU's "max" model does), and
   every page-table walk then has five levels instead of four. Such a kernel
   gives a program an address above 2^48 only when the program asks for one,
   which is what this does. */
static void probe_va_bits(void) {
    result* r = add_result("user_va_bits", "bits");
#if defined(__linux__) && defined(__aarch64__)
    void* m = mmap((void*)(1ull << 51), 4096, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    if (m == MAP_FAILED) {
        snprintf(r->note, sizeof(r->note), "mmap failed");
        return;
    }
    r->value = ((uintptr_t)m >> 48) ? 52.0 : 48.0;
    snprintf(r->note, sizeof(r->note), "mmap with a hint at 2^51 returned %p", m);
    munmap(m, 4096);
    r->ok = 1;
#else
    snprintf(r->note, sizeof(r->note), "arm64 Linux only");
#endif
}

/* ---- context switches ---------------------------------------------------- */

/* Two processes on one CPU pass a byte back and forth through pipes, so
   every read blocks and the kernel switches address space. With `pages` > 0
   each side also touches that many pages of its own memory after it wakes:
   what a switch costs a program that then goes on to use its memory. Under
   QEMU's TCG a switch between address spaces empties the soft TLB. */
static void bench_ctx_switch(const char* name, uint64_t rounds, int pages, int child_cpu) {
    result* r = add_result(name, "ns/switch");
#if defined(__linux__)
    if (child_cpu > 0 && cpu_count() <= child_cpu) {
        snprintf(r->note, sizeof(r->note), "needs %d CPUs", child_cpu + 1);
        return;
    }
    int ab[2], ba[2];
    if (pipe(ab) || pipe(ba)) {
        snprintf(r->note, sizeof(r->note), "pipe failed");
        return;
    }
    cpu_set_t one;
    CPU_ZERO(&one);
    CPU_SET(0, &one);
    cpu_set_t before;
    int had = sched_getaffinity(0, sizeof(before), &before) == 0;
    sched_setaffinity(0, sizeof(one), &one);
    const size_t page = 4096, len = (size_t)(pages > 0 ? pages : 1) * page;
    pid_t child = fork();
    if (child < 0) {
        snprintf(r->note, sizeof(r->note), "fork failed");
        return;
    }
    volatile unsigned char* mem = (volatile unsigned char*)malloc(len);
    if (!mem) _exit(1);
    for (size_t i = 0; i < len; i += page) mem[i] = 1;
    unsigned char byte = 0;
    if (child == 0) {
        /* Without the parent's ends: its close() must end our read(). */
        close(ab[1]);
        close(ba[0]);
        if (child_cpu > 0) {
            /* The parent stays on CPU 0: every wake then goes to a CPU that
               went idle while its process was blocked. */
            cpu_set_t other;
            CPU_ZERO(&other);
            CPU_SET(child_cpu, &other);
            sched_setaffinity(0, sizeof(other), &other);
        }
        for (;;) {
            if (read(ab[0], &byte, 1) != 1) _exit(0);
            for (int i = 0; i < pages; ++i) byte += mem[(size_t)i * page];
            if (write(ba[1], &byte, 1) != 1) _exit(0);
        }
    }
    close(ab[0]);
    close(ba[1]);
    double t0 = now_s();
    uint64_t done = 0;
    for (; done < rounds; ++done) {
        if (write(ab[1], &byte, 1) != 1 || read(ba[0], &byte, 1) != 1) break;
        for (int i = 0; i < pages; ++i) byte += mem[(size_t)i * page];
    }
    double dt = now_s() - t0;
    close(ab[1]);
    close(ba[0]);
    waitpid(child, NULL, 0);
    if (had) sched_setaffinity(0, sizeof(before), &before);
    free((void*)mem);
    g_sink = byte;
    if (done == 0) {
        snprintf(r->note, sizeof(r->note), "no round trip completed");
        return;
    }
    r->seconds = dt;
    r->value = dt / (double)(2 * done) * 1e9;
    if (child_cpu > 0) {
        snprintf(r->note, sizeof(r->note), "pipe ping-pong between CPU 0 and CPU %d", child_cpu);
    } else {
        snprintf(r->note, sizeof(r->note), "pipe ping-pong on one CPU, %d pages touched per wake", pages);
    }
    r->ok = 1;
#else
    (void)rounds;
    (void)pages;
    (void)child_cpu;
    snprintf(r->note, sizeof(r->note), "not measured on this OS");
#endif
}

/* ---- instruction throughput ------------------------------------------- */

static void bench_ipc(uint64_t iters) {
    result* r = add_result("ipc", "Gops/s");
    uint64_t a = 1, b = 2, c = 3, d = 4, e = 5, f = 6, g = 7, h = 8;
    double t0 = now_s();
    for (uint64_t i = 0; i < iters; ++i) {
        /* Eight independent dependency chains: limited by issue width. */
        a += i; b += a ^ i; c += i; d += c ^ i;
        e += i; f += e ^ i; g += i; h += g ^ i;
#if defined(__GNUC__)
        __asm__ volatile("" : "+r"(a), "+r"(c), "+r"(e), "+r"(g));
#endif
    }
    double dt = now_s() - t0;
    g_sink = a ^ b ^ c ^ d ^ e ^ f ^ g ^ h;
    r->seconds = dt;
    r->value = (double)iters * 12.0 / dt / 1e9;
    snprintf(r->note, sizeof(r->note), "8 independent add chains");
    r->ok = 1;
}

/* ---- JIT translation overhead ----------------------------------------- */

/*
 * Writes `blocks` distinct small functions into fresh executable memory and
 * times their first call (the emulator must translate each one) against a
 * second call (served from the translation cache). On native hardware the
 * difference is only cache/TLB misses; under QEMU TCG it is the cost of
 * translating a block. Then rewrites the code to measure invalidation.
 */
#if !defined(_WIN32) && (defined(__aarch64__) || defined(__x86_64__))
#define HAVE_JIT_BENCH 1
#endif

#ifdef HAVE_JIT_BENCH
enum { FN_INSNS = 32 };

static size_t emit_fn(uint8_t* p, uint32_t k) {
#if defined(__aarch64__)
    uint32_t* w = (uint32_t*)p;
    size_t n = 0;
    w[n++] = 0x52800000u | ((k & 0xFFFFu) << 5);           /* movz w0, #k */
    for (int i = 0; i < FN_INSNS; ++i)
        w[n++] = 0x11000400u | ((uint32_t)(i & 7) << 10);  /* add w0, w0, #(1 + (i&7)<<?) */
    w[n++] = 0xD65F03C0u;                                  /* ret */
    return n * 4;
#else
    size_t n = 0;
    p[n++] = 0xB8; /* mov eax, imm32 */
    memcpy(p + n, &k, 4);
    n += 4;
    for (int i = 0; i < FN_INSNS; ++i) {
        p[n++] = 0x83; p[n++] = 0xC0; p[n++] = (uint8_t)(1 + (i & 7)); /* add eax, imm8 */
    }
    p[n++] = 0xC3; /* ret */
    return n;
#endif
}

static void bench_jit(int blocks) {
    result* r = add_result("jit_translate", "us/block");
    size_t stride = 512;
    size_t len = (size_t)blocks * stride;
    uint8_t* mem = (uint8_t*)mmap(NULL, len, PROT_READ | PROT_WRITE | PROT_EXEC, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    if (mem == MAP_FAILED) {
        snprintf(r->note, sizeof(r->note), "W+X mapping refused");
        return;
    }
    typedef uint32_t (*fn_t)(void);
    for (int i = 0; i < blocks; ++i) emit_fn(mem + (size_t)i * stride, (uint32_t)i);
    __builtin___clear_cache((char*)mem, (char*)mem + len);

    uint64_t s = 0;
    double t0 = now_s();
    for (int i = 0; i < blocks; ++i) s += ((fn_t)(void*)(mem + (size_t)i * stride))();
    double cold = now_s() - t0;
    t0 = now_s();
    for (int i = 0; i < blocks; ++i) s += ((fn_t)(void*)(mem + (size_t)i * stride))();
    double warm = now_s() - t0;

    /* Rewrite every function (self-modifying code) and call again. */
    for (int i = 0; i < blocks; ++i) emit_fn(mem + (size_t)i * stride, (uint32_t)(i + 1));
    __builtin___clear_cache((char*)mem, (char*)mem + len);
    t0 = now_s();
    for (int i = 0; i < blocks; ++i) s += ((fn_t)(void*)(mem + (size_t)i * stride))();
    double rewrite = now_s() - t0;
    g_sink = s;
    munmap(mem, len);

    r->seconds = cold + warm + rewrite;
    r->value = (cold - warm) / blocks * 1e6;
    snprintf(r->note, sizeof(r->note), "cold %.2f warm %.3f rewrite %.2f us/block", cold / blocks * 1e6,
             warm / blocks * 1e6, rewrite / blocks * 1e6);
    r->ok = 1;
}
#endif

/* ---- driver ------------------------------------------------------------ */

static void print_json(int threads, int quick) {
    printf("{\n  \"tool\": \"ideck-bench\",\n  \"version\": \"0.1.0\",\n");
#if defined(__aarch64__)
    const char* arch = "aarch64";
#elif defined(__x86_64__) || defined(_M_X64)
    const char* arch = "x86_64";
#else
    const char* arch = "unknown";
#endif
    printf("  \"arch\": \"%s\",\n  \"cpus\": %d,\n  \"threads\": %d,\n  \"quick\": %s,\n", arch, cpu_count(),
           threads, quick ? "true" : "false");
    printf("  \"results\": [\n");
    for (int i = 0; i < g_nresults; ++i) {
        result* r = &g_results[i];
        printf("    {\"name\": \"%s\", \"unit\": \"%s\", \"ok\": %s, \"value\": %.4f, \"seconds\": %.4f, "
               "\"note\": \"%s\"}%s\n",
               r->name, r->unit, r->ok ? "true" : "false", r->value, r->seconds, r->note,
               i + 1 < g_nresults ? "," : "");
    }
    printf("  ]\n}\n");
}

/* ---- glibc memcpy ---------------------------------------------------------
 * This binary is static musl, so bench_memory measures musl's memcpy. Steam,
 * Chromium and games use glibc's, which picks its routine at run time: with
 * FEAT_MOPS (QEMU's "max" CPU) glibc 2.41 copies with CPYP/CPYM/CPYE, which
 * QEMU implements with a host memmove. Debian's python3 copies a buffer
 * into another through glibc, so that rate is what those programs get.
 */
static void bench_memcpy_glibc(size_t bytes, int reps) {
    result* r = add_result("mem_copy_glibc", "MB/s");
#if defined(__linux__)
    char cmd[512];
    snprintf(cmd, sizeof(cmd),
             "python3 -c 'import time\n"
             "n=%zu; r=%d\n"
             "a=bytearray(b\"Z\")*n; d=bytearray(n); m=memoryview(d); m[:]=a\n"
             "t=time.perf_counter()\n"
             "for i in range(r): m[:]=a\n"
             "print(n*r/(time.perf_counter()-t)/1e6)' 2>/dev/null",
             bytes, reps);
    double t0 = now_s();
    FILE* p = popen(cmd, "r");
    double v = 0;
    int got = p ? fscanf(p, "%lf", &v) : 0;
    int rc = p ? pclose(p) : -1;
    r->seconds = now_s() - t0;
    if (got == 1 && rc == 0 && v > 0) {
        r->value = v;
        r->ok = 1;
        snprintf(r->note, sizeof(r->note), "python3 buffer copy %zu MiB x%d", bytes >> 20, reps);
    } else {
        snprintf(r->note, sizeof(r->note), "python3 not available or failed");
    }
#else
    (void)bytes;
    (void)reps;
    snprintf(r->note, sizeof(r->note), "Linux guest only");
#endif
}

int main(int argc, char** argv) {
    int json = 0, quick = 0, kernel_only = 0, threads = cpu_count();
    for (int i = 1; i < argc; ++i) {
        if (!strcmp(argv[i], "--json")) json = 1;
        else if (!strcmp(argv[i], "--quick")) quick = 1;
        else if (!strcmp(argv[i], "--threads") && i + 1 < argc) threads = atoi(argv[++i]);
        else if (!strcmp(argv[i], "--only") && i + 1 < argc && !strcmp(argv[i + 1], "kernel")) {
            /* Only what goes through the kernel (and memory latency, which
               follows the page-table depth): for kernel parameter A/B boots. */
            kernel_only = 1;
            ++i;
        } else {
            fprintf(stderr, "usage: ideck-bench [--json] [--quick] [--threads N] [--only kernel]\n");
            return 2;
        }
    }
    if (threads < 1) threads = 1;
    if (threads > 64) threads = 64;

    /* Sizes chosen to run ~1-3 s each on a native core; scaled down by
       --quick for interpreter builds where everything is far slower. */
    uint64_t int_iters = quick ? 2000000ull : 50000000ull;
    int fp_n = quick ? 96 : 384;
    size_t mem = (size_t)(quick ? 16 : 64) << 20;
    int mem_reps = quick ? 2 : 8;

    if (!kernel_only) {
        bench_int_single(int_iters);
        double single = g_results[g_nresults - 1].value;
        bench_fp_single(fp_n);
        bench_fp_scalar(quick ? 20000 : 400000);
        bench_fp_vector(quick ? 2000 : 40000);
        bench_fp_convert(quick ? 128 : 512, 200);
        bench_int_multi(int_iters, threads, single);
        bench_memory(mem, mem_reps);
        bench_memcpy_glibc(mem, mem_reps);
    }
    bench_latency(mem, quick ? 2000000ull : 20000000ull);
    bench_syscall(quick ? 100000ull : 2000000ull);
    bench_pipe_rw(quick ? 20000ull : 400000ull);
    bench_page_fault(mem, quick ? 1 : 8);
    bench_ctx_switch("ctx_switch", quick ? 5000ull : 100000ull, 0, 0);
    bench_ctx_switch("ctx_switch_64p", quick ? 5000ull : 100000ull, 64, 0);
    bench_ctx_switch("wake_other_cpu", quick ? 2000ull : 20000ull, 0, 1);
    probe_va_bits();
    if (!kernel_only) {
        bench_ipc(quick ? 20000000ull : 400000000ull);
#ifdef HAVE_JIT_BENCH
        bench_jit(quick ? 512 : 4096);
#else
        {
            result* r = add_result("jit_translate", "us/block");
            snprintf(r->note, sizeof(r->note), "not measured on this OS/arch");
        }
#endif
    }

    if (json) {
        print_json(threads, quick);
    } else {
        for (int i = 0; i < g_nresults; ++i) {
            result* r = &g_results[i];
            if (r->ok) printf("%-14s %12.2f %-9s %s\n", r->name, r->value, r->unit, r->note);
            else printf("%-14s %12s %-9s %s\n", r->name, "n/a", r->unit, r->note);
        }
    }
    return 0;
}
