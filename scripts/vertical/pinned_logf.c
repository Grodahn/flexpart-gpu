/* Print logf words of the C library: for the argument words on stdin, or for a word range. */
#include <gnu/libc-version.h>
#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static void write_logarithm(uint32_t word)
{
    float value;
    memcpy(&value, &word, sizeof value);
    value = logf(value);
    if (fwrite(&value, sizeof value, 1, stdout) != 1)
        exit(1);
}

int main(int count, char **arguments)
{
    uint32_t word;
    if (count == 2 && strcmp(arguments[1], "version") == 0)
        return puts(gnu_get_libc_version()) < 0;
    if (count == 3) {
        uint32_t end = strtoul(arguments[2], NULL, 0);
        for (word = strtoul(arguments[1], NULL, 0); word < end; word++)
            write_logarithm(word);
    } else {
        while (fread(&word, sizeof word, 1, stdin) == 1)
            write_logarithm(word);
    }
    return fflush(stdout) != 0 || ferror(stdin);
}
