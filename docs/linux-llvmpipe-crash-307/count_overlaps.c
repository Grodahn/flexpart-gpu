/*
 * Counts how often a test process enters the loader race of #307, crash or not.
 * Diagnostic LD_PRELOAD library; it changes no argument and no result.
 *
 *   cc -shared -fPIC -O1 count_overlaps.c -ldl -o count_overlaps.so
 *   LD_PRELOAD=./count_overlaps.so OVERLAPS_OUT=overlaps.txt <test binary>
 *
 * An overlap is a debug-utils call during which another thread was inside vkDestroyDevice.
 * wgpu resolves Vulkan through dlsym("vkGetInstanceProcAddr"), so that is the hook.
 */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <vulkan/vulkan.h>

static atomic_long destroying, destroyed, created, calls, overlaps;
static PFN_vkGetInstanceProcAddr next_instance;
static PFN_vkGetDeviceProcAddr next_device;
static PFN_vkCreateDevice next_create;
static PFN_vkDestroyDevice next_destroy;
static PFN_vkSetDebugUtilsObjectNameEXT next_name;
static PFN_vkCmdBeginDebugUtilsLabelEXT next_begin;
static PFN_vkCmdEndDebugUtilsLabelEXT next_end;

/* Destructions seen at the start of a call; the call overlaps if one was active or began. */
static long enter(void) { return atomic_load(&destroying) ? -1 : atomic_load(&destroyed); }
static void leave(long seen) {
    calls++;
    if (seen < 0 || atomic_load(&destroying) || atomic_load(&destroyed) != seen) overlaps++;
}

static VkResult name(VkDevice device, const VkDebugUtilsObjectNameInfoEXT *info) {
    long seen = enter();
    VkResult result = next_name(device, info);
    leave(seen);
    return result;
}
static void begin(VkCommandBuffer commands, const VkDebugUtilsLabelEXT *label) {
    long seen = enter();
    next_begin(commands, label);
    leave(seen);
}
static void end(VkCommandBuffer commands) {
    long seen = enter();
    next_end(commands);
    leave(seen);
}
static VkResult create(VkPhysicalDevice physical, const VkDeviceCreateInfo *info,
                       const VkAllocationCallbacks *allocator, VkDevice *device) {
    created++;
    return next_create(physical, info, allocator, device);
}
static void destroy(VkDevice device, const VkAllocationCallbacks *allocator) {
    destroying++;
    next_destroy(device, allocator);
    destroyed++;
    destroying--;
}

static PFN_vkVoidFunction device_address(VkDevice device, const char *symbol);
static PFN_vkVoidFunction wrap(const char *symbol, PFN_vkVoidFunction real) {
    if (!real) return real;
#define WRAP(text, slot, wrapper)              \
    if (!strcmp(symbol, text)) {               \
        slot = (void *)real;                   \
        return (PFN_vkVoidFunction)wrapper;    \
    }
    WRAP("vkGetDeviceProcAddr", next_device, device_address)
    WRAP("vkCreateDevice", next_create, create)
    WRAP("vkDestroyDevice", next_destroy, destroy)
    WRAP("vkSetDebugUtilsObjectNameEXT", next_name, name)
    WRAP("vkCmdBeginDebugUtilsLabelEXT", next_begin, begin)
    WRAP("vkCmdEndDebugUtilsLabelEXT", next_end, end)
    return real;
}
static PFN_vkVoidFunction device_address(VkDevice device, const char *symbol) {
    return wrap(symbol, next_device(device, symbol));
}
static PFN_vkVoidFunction instance_address(VkInstance instance, const char *symbol) {
    return wrap(symbol, next_instance(instance, symbol));
}

void *dlsym(void *restrict handle, const char *restrict symbol) {
    static void *(*real)(void *, const char *);
    if (!real) real = dlvsym(RTLD_NEXT, "dlsym", "GLIBC_2.2.5");
    void *address = real(handle, symbol);
    if (address && !strcmp(symbol, "vkGetInstanceProcAddr")) {
        next_instance = address;
        return instance_address;
    }
    return address;
}

__attribute__((destructor)) static void report(void) {
    const char *path = getenv("OVERLAPS_OUT");
    FILE *out = path && next_instance ? fopen(path, "a") : NULL;
    if (!out) return;
    fprintf(out, "devices created %ld destroyed %ld, debug-utils calls %ld, overlaps %ld\n", created, destroyed, calls,
            overlaps);
    fclose(out);
}
