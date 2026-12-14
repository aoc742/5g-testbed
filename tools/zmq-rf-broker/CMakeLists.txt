cmake_minimum_required(VERSION 3.16)
project(zmq_rf_broker LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)

find_package(Threads REQUIRED)
find_package(PkgConfig REQUIRED)
pkg_check_modules(ZMQ REQUIRED IMPORTED_TARGET libzmq)

add_library(zmq_rf_broker_core STATIC
    src/channel_matrix.cpp
    src/control_server.cpp
    src/broker.cpp
)
target_include_directories(zmq_rf_broker_core PUBLIC src)
target_link_libraries(zmq_rf_broker_core PUBLIC PkgConfig::ZMQ Threads::Threads)
target_compile_options(zmq_rf_broker_core PRIVATE -Wall -Wextra -Wpedantic)

add_executable(zmq-rf-broker src/main.cpp)
target_link_libraries(zmq-rf-broker PRIVATE zmq_rf_broker_core)
target_compile_options(zmq-rf-broker PRIVATE -Wall -Wextra -Wpedantic)

option(BUILD_TESTING "Build GTest unit tests" ON)
if(BUILD_TESTING)
    enable_testing()
    find_package(GTest REQUIRED)
    add_executable(zmq_rf_broker_test tests/zmq_rf_broker_test.cpp)
    target_link_libraries(zmq_rf_broker_test PRIVATE zmq_rf_broker_core GTest::gtest GTest::gtest_main)
    target_compile_options(zmq_rf_broker_test PRIVATE -Wall -Wextra -Wpedantic)
    include(GoogleTest)
    gtest_discover_tests(zmq_rf_broker_test)
endif()
