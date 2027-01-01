cmake_minimum_required(VERSION 3.21)

project(
	AnthroCore
	VERSION 0.1.2
	LANGUAGES CXX
)

set(CMAKE_CXX_STANDARD 23)
set(CMAKE_CXX_STANDARD_REQUIRED ON)

include(FetchContent)

# Optional local checkout cache for offline/fast local builds (never required)
set(ANTHROCORE_EXTERN_DIR "" CACHE PATH "Optional local directory containing fmt, spdlog, mmio, and CommonLibF4")

list(PREPEND CMAKE_PREFIX_PATH "${CMAKE_CURRENT_SOURCE_DIR}/cmake")

set(FMT_TEST OFF CACHE BOOL "" FORCE)
set(FMT_DOC OFF CACHE BOOL "" FORCE)
set(FMT_INSTALL ON CACHE BOOL "" FORCE)

set(SPDLOG_BUILD_EXAMPLE OFF CACHE BOOL "" FORCE)
set(SPDLOG_BUILD_TESTS OFF CACHE BOOL "" FORCE)
set(SPDLOG_INSTALL ON CACHE BOOL "" FORCE)
set(SPDLOG_FMT_EXTERNAL ON CACHE BOOL "" FORCE)

set(BUILD_TESTING OFF CACHE BOOL "" FORCE)

if(ANTHROCORE_EXTERN_DIR AND EXISTS "${ANTHROCORE_EXTERN_DIR}/CommonLibF4/CommonLibF4/CMakeLists.txt")
	message(STATUS "AnthroCore: Using local dependency cache at ${ANTHROCORE_EXTERN_DIR}")
	add_subdirectory("${ANTHROCORE_EXTERN_DIR}/fmt" "${CMAKE_BINARY_DIR}/extern/fmt" EXCLUDE_FROM_ALL)
	add_subdirectory("${ANTHROCORE_EXTERN_DIR}/spdlog" "${CMAKE_BINARY_DIR}/extern/spdlog" EXCLUDE_FROM_ALL)
	add_subdirectory("${ANTHROCORE_EXTERN_DIR}/mmio" "${CMAKE_BINARY_DIR}/extern/mmio" EXCLUDE_FROM_ALL)
	add_subdirectory("${ANTHROCORE_EXTERN_DIR}/CommonLibF4/CommonLibF4" "${CMAKE_BINARY_DIR}/extern/CommonLibF4" EXCLUDE_FROM_ALL)
else()
	FetchContent_Declare(
		fmt
		GIT_REPOSITORY https://github.com/fmtlib/fmt.git
		GIT_TAG e69e5f977d458f2650bb346dadf2ad30c5320281
		GIT_SHALLOW TRUE
	)
	FetchContent_Declare(
		spdlog
		GIT_REPOSITORY https://github.com/gabime/spdlog.git
		GIT_TAG 27cb4c76708608465c413f6d0e6b8d99a4d84302
		GIT_SHALLOW TRUE
	)
	FetchContent_Declare(
		mmio
		GIT_REPOSITORY https://github.com/Ryan-rsm-McKenzie/mmio.git
		GIT_TAG b13cc7e0b4290b9379b2376314f86f304aaf8c34
		GIT_SHALLOW TRUE
	)
	FetchContent_Declare(
		CommonLibF4
		GIT_REPOSITORY https://github.com/powerof3/CommonLibF4.git
		GIT_TAG 707f6fa22324f35381492d56702bfbd80c1fd4a0
		GIT_SHALLOW TRUE
		SOURCE_SUBDIR CommonLibF4
	)

	FetchContent_MakeAvailable(fmt spdlog mmio CommonLibF4)

	# Compatibility fix for MSVC 14.52+ (VS 2026) strict C++23 P2266R3 implicit-move on return:
	# upstream CommonLibF4 hkVector4.h:136 returns a local variable by non-const reference.
	set(_HK_VEC4 "${commonlibf4_SOURCE_DIR}/CommonLibF4/include/RE/Havok/hkVector4.h")
	if(EXISTS "${_HK_VEC4}")
		file(READ "${_HK_VEC4}" _HK_VEC4_SRC)
		string(REPLACE "hkVector4f& GetNormalized()" "hkVector4f GetNormalized()" _HK_VEC4_PATCHED "${_HK_VEC4_SRC}")
		if(NOT _HK_VEC4_PATCHED STREQUAL _HK_VEC4_SRC)
			file(WRITE "${_HK_VEC4}" "${_HK_VEC4_PATCHED}")
			message(STATUS "AnthroCore: Patched CommonLibF4 hkVector4.h GetNormalized() for MSVC C++23")
		endif()
	endif()
endif()

target_link_libraries(CommonLibF4 PUBLIC fmt::fmt)

add_library(
	${PROJECT_NAME}
	SHARED
	src/PCH.h
	src/AuthorOptOut.h
	src/BodyBuildManager.h
	src/BodyBuildManager.cpp
	src/MenuFrameworkUI.h
	src/MenuFrameworkUI.cpp
	src/RacePicker.h
	src/RacePicker.cpp
	src/RaceRegistry.h
	src/RaceRegistry.cpp
	src/RuntimeController.h
	src/RuntimeController.cpp
	src/main.cpp
)

target_compile_features(${PROJECT_NAME} PRIVATE cxx_std_23)

target_compile_definitions(
	${PROJECT_NAME}
	PRIVATE
		WINVER=0x0601
		_WIN32_WINNT=0x0601
		UNICODE
		_UNICODE
		NOMINMAX
		_SILENCE_CXX23_ALIGNED_STORAGE_DEPRECATION_WARNING
)

if(MSVC)
	target_compile_options(
		${PROJECT_NAME}
		PRIVATE
			/W4
			/permissive-
			/Zc:preprocessor
			/EHsc
			/wd4100
			/wd4201
			/wd4324
	)
endif()

target_precompile_headers(
	${PROJECT_NAME}
	PRIVATE
		src/PCH.h
)

target_link_libraries(
	${PROJECT_NAME}
	PRIVATE
		CommonLibF4::CommonLibF4
)
