CXX := c++
CXXFLAGS := -std=c++17 -O3 -pthread -Wall -Wextra -Iinclude
DEBUGFLAGS := -std=c++17 -O0 -g -pthread -fno-omit-frame-pointer -Wall -Wextra -Iinclude

BUILD := build

.PHONY: all test bench bench-debug clean

all: $(BUILD)/test_order_book $(BUILD)/test_spsc_ring_buffer $(BUILD)/test_fix_protocol $(BUILD)/bench_engine $(BUILD)/feed_server $(BUILD)/feed_client

$(BUILD):
	mkdir -p $(BUILD)

$(BUILD)/test_order_book: tests/test_order_book.cpp include/lob/*.hpp | $(BUILD)
	$(CXX) $(CXXFLAGS) tests/test_order_book.cpp -o $@

$(BUILD)/test_spsc_ring_buffer: tests/test_spsc_ring_buffer.cpp include/lob/*.hpp | $(BUILD)
	$(CXX) $(CXXFLAGS) tests/test_spsc_ring_buffer.cpp -o $@

$(BUILD)/test_fix_protocol: tests/test_fix_protocol.cpp include/lob/*.hpp | $(BUILD)
	$(CXX) $(CXXFLAGS) tests/test_fix_protocol.cpp -o $@

$(BUILD)/bench_engine: bench/bench_engine.cpp include/lob/*.hpp | $(BUILD)
	$(CXX) $(CXXFLAGS) bench/bench_engine.cpp -o $@

$(BUILD)/bench_engine_debug: bench/bench_engine.cpp include/lob/*.hpp | $(BUILD)
	$(CXX) $(DEBUGFLAGS) bench/bench_engine.cpp -o $@

$(BUILD)/feed_server: bench/feed_server.cpp include/lob/*.hpp | $(BUILD)
	$(CXX) $(CXXFLAGS) bench/feed_server.cpp -o $@

$(BUILD)/feed_client: bench/feed_client.cpp include/lob/*.hpp | $(BUILD)
	$(CXX) $(CXXFLAGS) bench/feed_client.cpp -o $@

test: $(BUILD)/test_order_book $(BUILD)/test_spsc_ring_buffer $(BUILD)/test_fix_protocol
	./$(BUILD)/test_order_book
	./$(BUILD)/test_spsc_ring_buffer
	./$(BUILD)/test_fix_protocol

bench: $(BUILD)/bench_engine
	./$(BUILD)/bench_engine

bench-debug: $(BUILD)/bench_engine_debug

clean:
	rm -rf $(BUILD)
