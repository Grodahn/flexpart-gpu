/*
 * Isolated reproduction of the Linux library-test crash (#307): plain Vulkan, no wgpu,
 * no shader, no FLEXPART-GPU code.
 *
 * One thread names an object of its own, live device. Other threads create and destroy
 * unrelated devices, each from its own instance, as concurrent library tests do.
 *
 *   cc -O1 -g -pthread loader_race.c -lvulkan -o loader_race
 *   ./loader_race MODE SECONDS CHURN_THREADS
 *
 * MODE: name    vkSetDebugUtilsObjectNameEXT while devices are destroyed (faults)
 *       label   vkCmdBegin/EndDebugUtilsLabelEXT while devices are destroyed (faults)
 *       control vkGetDeviceQueue instead of a debug-utils call (same churn)
 *       serial  the naming calls and the churn exclude each other through one mutex
 */
#include <pthread.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <vulkan/vulkan.h>

#define CHECK(call)                                                   \
    do {                                                              \
        VkResult result = (call);                                     \
        if (result != VK_SUCCESS) {                                   \
            fprintf(stderr, "%s returned %d\n", #call, result);       \
            exit(2);                                                  \
        }                                                             \
    } while (0)

static atomic_bool stop;
static atomic_ulong calls, devices;
static pthread_mutex_t exclusion = PTHREAD_MUTEX_INITIALIZER;
static int serial;

static VkInstance create_instance(VkPhysicalDevice *physical) {
    const char *extension = VK_EXT_DEBUG_UTILS_EXTENSION_NAME;
    VkApplicationInfo app = {.sType = VK_STRUCTURE_TYPE_APPLICATION_INFO, .apiVersion = VK_API_VERSION_1_1};
    VkInstanceCreateInfo info = {.sType = VK_STRUCTURE_TYPE_INSTANCE_CREATE_INFO,
                                 .pApplicationInfo = &app,
                                 .enabledExtensionCount = 1,
                                 .ppEnabledExtensionNames = &extension};
    VkInstance instance;
    CHECK(vkCreateInstance(&info, NULL, &instance));
    uint32_t count = 1;
    VkResult result = vkEnumeratePhysicalDevices(instance, &count, physical);
    if (count != 1 || (result != VK_SUCCESS && result != VK_INCOMPLETE)) {
        fprintf(stderr, "no Vulkan adapter\n");
        exit(2);
    }
    return instance;
}

static VkDevice create_device(VkPhysicalDevice physical) {
    float priority = 1.0f;
    VkDeviceQueueCreateInfo queue = {.sType = VK_STRUCTURE_TYPE_DEVICE_QUEUE_CREATE_INFO,
                                     .queueCount = 1,
                                     .pQueuePriorities = &priority};
    VkDeviceCreateInfo info = {.sType = VK_STRUCTURE_TYPE_DEVICE_CREATE_INFO,
                               .queueCreateInfoCount = 1,
                               .pQueueCreateInfos = &queue};
    VkDevice device;
    CHECK(vkCreateDevice(physical, &info, NULL, &device));
    return device;
}

static void *churn(void *unused) {
    (void)unused;
    VkPhysicalDevice physical;
    VkInstance instance = create_instance(&physical);
    while (!stop) {
        if (serial) pthread_mutex_lock(&exclusion);
        vkDestroyDevice(create_device(physical), NULL);
        if (serial) pthread_mutex_unlock(&exclusion);
        devices++;
    }
    vkDestroyInstance(instance, NULL);
    return NULL;
}

int main(int argc, char **argv) {
    if (argc != 4) return 2;
    const char *mode = argv[1];
    int seconds = atoi(argv[2]), churners = atoi(argv[3]);
    int label = !strcmp(mode, "label"), control = !strcmp(mode, "control");
    serial = !strcmp(mode, "serial");
    if (!label && !control && !serial && strcmp(mode, "name")) return 2;

    VkPhysicalDevice physical;
    VkInstance instance = create_instance(&physical);
    VkPhysicalDeviceProperties properties;
    vkGetPhysicalDeviceProperties(physical, &properties);
    printf("adapter: %s\n", properties.deviceName);
    fflush(stdout);
    VkDevice device = create_device(physical);
    VkQueue queue;
    vkGetDeviceQueue(device, 0, 0, &queue);

    VkCommandPoolCreateInfo pool_info = {.sType = VK_STRUCTURE_TYPE_COMMAND_POOL_CREATE_INFO};
    VkCommandPool pool;
    CHECK(vkCreateCommandPool(device, &pool_info, NULL, &pool));
    VkCommandBufferAllocateInfo allocate = {.sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_ALLOCATE_INFO,
                                            .commandPool = pool,
                                            .commandBufferCount = 1};
    VkCommandBuffer commands;
    CHECK(vkAllocateCommandBuffers(device, &allocate, &commands));
    VkCommandBufferBeginInfo begin = {.sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_BEGIN_INFO};

    PFN_vkSetDebugUtilsObjectNameEXT set_name =
        (PFN_vkSetDebugUtilsObjectNameEXT)vkGetDeviceProcAddr(device, "vkSetDebugUtilsObjectNameEXT");
    PFN_vkCmdBeginDebugUtilsLabelEXT begin_label =
        (PFN_vkCmdBeginDebugUtilsLabelEXT)vkGetDeviceProcAddr(device, "vkCmdBeginDebugUtilsLabelEXT");
    PFN_vkCmdEndDebugUtilsLabelEXT end_label =
        (PFN_vkCmdEndDebugUtilsLabelEXT)vkGetDeviceProcAddr(device, "vkCmdEndDebugUtilsLabelEXT");
    if (!set_name || !begin_label || !end_label) return 2;
    VkDebugUtilsObjectNameInfoEXT name = {.sType = VK_STRUCTURE_TYPE_DEBUG_UTILS_OBJECT_NAME_INFO_EXT,
                                          .objectType = VK_OBJECT_TYPE_COMMAND_POOL,
                                          .objectHandle = (uint64_t)pool,
                                          .pObjectName = "pool"};
    VkDebugUtilsLabelEXT text = {.sType = VK_STRUCTURE_TYPE_DEBUG_UTILS_LABEL_EXT, .pLabelName = "pass"};

    pthread_t threads[64];
    if (churners < 1 || churners > 64) return 2;
    for (int i = 0; i < churners; i++) pthread_create(&threads[i], NULL, churn, NULL);

    time_t end = time(NULL) + seconds;
    while (time(NULL) < end) {
        if (serial) pthread_mutex_lock(&exclusion);
        if (label) {
            CHECK(vkResetCommandPool(device, pool, 0));
            CHECK(vkBeginCommandBuffer(commands, &begin));
        }
        for (int i = 0; i < 1000; i++) {
            if (label) {
                begin_label(commands, &text);
                end_label(commands);
            } else if (control) {
                vkGetDeviceQueue(device, 0, 0, &queue);
            } else {
                CHECK(set_name(device, &name));
            }
        }
        if (label) CHECK(vkEndCommandBuffer(commands));
        if (serial) pthread_mutex_unlock(&exclusion);
        calls += 1000;
    }
    stop = 1;
    for (int i = 0; i < churners; i++) pthread_join(threads[i], NULL);
    vkDestroyDevice(device, NULL);
    vkDestroyInstance(instance, NULL);
    printf("clean: %lu calls, %lu devices destroyed\n", calls, devices);
    return 0;
}
