CXX := c++
CXXFLAGS := -std=c++17 -O3 -Wall -Wextra -Iinclude
DEBUGFLAGS := -std=c++17 -O0 -g -fno-omit-frame-pointer -Wall -Wextra -Iinclude

BUILD := build

.PHONY: all test bench bench-debug clean

all: $(BUILD)/test_order_book $(BUILD)/bench_engine

$(BUILD):
	mkdir -p $(BUILD)

$(BUILD)/test_order_book: tests/test_order_book.cpp include/lob/*.hpp | $(BUILD)
	$(CXX) $(CXXFLAGS) tests/test_order_book.cpp -o $@

$(BUILD)/bench_engine: bench/bench_engine.cpp include/lob/*.hpp | $(BUILD)
	$(CXX) $(CXXFLAGS) bench/bench_engine.cpp -o $@

$(BUILD)/bench_engine_debug: bench/bench_engine.cpp include/lob/*.hpp | $(BUILD)
	$(CXX) $(DEBUGFLAGS) bench/bench_engine.cpp -o $@

test: $(BUILD)/test_order_book
	./$(BUILD)/test_order_book

bench: $(BUILD)/bench_engine
	./$(BUILD)/bench_engine

bench-debug: $(BUILD)/bench_engine_debug

clean:
	rm -rf $(BUILD)
