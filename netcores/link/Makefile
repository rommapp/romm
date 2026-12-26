# Two gambatte machines in one core. Run inside the gambatte checkout by build.py.
LINK_DIR ?= .
CORE_DIR := libgambatte/src
STATIC_LINKING := 1
include Makefile.common

SOURCES_CXX := $(filter-out %/libretro.cpp,$(SOURCES_CXX))
SOURCES_C := $(CORE_DIR)/../libretro/blipper.c $(CORE_DIR)/../libretro/gambatte_log.c
OBJECTS := $(SOURCES_CXX:.cpp=.o) $(SOURCES_C:.c=.o) link.o

# The same flags as upstream, plus the serial port and 32-bit colour.
FLAGS := -O2 -DNDEBUG -D__LIBRETRO__ -DHAVE_STDINT_H -DHAVE_INTTYPES_H \
	-DHAVE_NETWORK $(INCFLAGS) -I$(LINK_DIR)/../shim
CXXFLAGS := $(FLAGS) -std=c++98 -fno-exceptions -fno-rtti

gambatte_link.a: $(OBJECTS)
	rm -f $@
	$(AR) rcs $@ $^

link.o: $(LINK_DIR)/link.cpp $(LINK_DIR)/../shim/netcore.h
	$(CXX) $(FLAGS) -std=c++17 -fno-exceptions -fno-rtti -c -o $@ $<

%.o: %.cpp
	$(CXX) $(CXXFLAGS) -c -o $@ $<

%.o: %.c
	$(CC) $(FLAGS) -c -o $@ $<
