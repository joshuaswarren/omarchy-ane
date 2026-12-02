CFLAGS ?= -Wall -Werror -O2

all: main.out

main.out: main.c ../../ane/src/ane_iova.h
	gcc $(CFLAGS) -I../../ane/src main.c -o main.out

check: main.out
	./main.out

clean:
	rm -f *.out

.PHONY: all check clean
