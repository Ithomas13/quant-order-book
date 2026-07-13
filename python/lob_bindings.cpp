// pybind11 bindings exposing the real C++ matching engine to Python.
//
// This is what makes Phase 4 real: before this file, the Python research
// layer computed signals over raw trade data with no engine involved at
// all. After this file, Python code can submit/cancel real orders into the
// actual OrderBook<PoolNodeAllocator> template instantiation and read real
// fills back — the same matching logic exercised by the C++ correctness
// tests and benchmarks, not a reimplementation.

#include <pybind11/pybind11.h>
#include <pybind11/stl.h>

#include "lob/allocator.hpp"
#include "lob/order_book.hpp"

namespace py = pybind11;
using namespace lob;

using PyOrderBook = OrderBook<PoolNodeAllocator>;

PYBIND11_MODULE(lob_py, m) {
    m.doc() = "Python bindings for the C++ limit order book / matching engine.";

    py::enum_<Side>(m, "Side")
        .value("Buy", Side::Buy)
        .value("Sell", Side::Sell);

    py::class_<Fill>(m, "Fill")
        .def_readonly("resting_id", &Fill::restingId)
        .def_readonly("incoming_id", &Fill::incomingId)
        .def_readonly("price", &Fill::price)
        .def_readonly("qty", &Fill::qty)
        .def("__repr__", [](const Fill& f) {
            return "Fill(resting_id=" + std::to_string(f.restingId) +
                   ", incoming_id=" + std::to_string(f.incomingId) +
                   ", price=" + std::to_string(f.price) +
                   ", qty=" + std::to_string(f.qty) + ")";
        });

    py::class_<PyOrderBook>(m, "OrderBook")
        .def(py::init([](size_t poolCapacity) {
                 return new PyOrderBook(PoolNodeAllocator(poolCapacity));
             }),
             py::arg("pool_capacity") = 1'000'000,
             "Create an order book backed by a preallocated arena of the given "
             "node capacity (falls back to heap allocation if exceeded).")
        .def("submit_limit", [](PyOrderBook& book, OrderId id, Side side, Price price,
                                 Qty qty, Timestamp seq) {
                 return book.submitLimit(id, side, price, qty, seq);
             },
             py::arg("id"), py::arg("side"), py::arg("price"), py::arg("qty"), py::arg("seq"),
             "Submit a limit order; matches against the opposite side first "
             "(price-time priority), rests any remainder. Returns the list of Fills.")
        .def("cancel", &PyOrderBook::cancel, py::arg("id"),
             "Cancel a resting order by id. Returns False if it no longer exists.")
        .def("reduce_qty", &PyOrderBook::reduceQty, py::arg("id"), py::arg("new_qty"),
             "Shrink a resting order's quantity in place, preserving time priority.")
        .def("has_bid", &PyOrderBook::hasBid)
        .def("has_ask", &PyOrderBook::hasAsk)
        .def("best_bid", &PyOrderBook::bestBid)
        .def("best_ask", &PyOrderBook::bestAsk)
        .def("best_bid_qty", &PyOrderBook::bestBidQty)
        .def("best_ask_qty", &PyOrderBook::bestAskQty)
        .def("order_count", &PyOrderBook::orderCount)
        .def("bid_levels", &PyOrderBook::bidLevels)
        .def("ask_levels", &PyOrderBook::askLevels);
}
