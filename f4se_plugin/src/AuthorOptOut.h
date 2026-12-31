#pragma once

#include <algorithm>
#include <array>
#include <cctype>
#include <string>
#include <string_view>

namespace AnthroCore::AuthorOptOut
{
	// Compiled-in author opt-out registry.
	// Maintained by repository maintainers to honor mod authors who prefer AnthroCore
	// not interact with their plugins or custom races. Intentionally compiled into the
	// binary rather than exposed in player-facing INI files.
	//
	// Entries are matched case-insensitively.
	// To request addition/removal, open an issue or PR on the AnthroCore repository.

	inline constexpr std::array<std::string_view, 0> kOptedOutPlugins = {};
	inline constexpr std::array<std::string_view, 0> kOptedOutRaceEdids = {};
	inline constexpr std::array<std::string_view, 0> kOptedOutRacePrefixes = {};

	inline std::string NormalizeLower(std::string_view a_sv)
	{
		std::string out(a_sv);
		for (char& c : out) {
			c = static_cast<char>(std::tolower(static_cast<unsigned char>(c)));
		}
		return out;
	}

	[[nodiscard]] inline bool IsOptedOut(
		std::string_view a_pluginName,
		std::string_view a_raceEdid) noexcept
	{
		const std::string plugL = NormalizeLower(a_pluginName);
		const std::string edidL = NormalizeLower(a_raceEdid);

		for (std::string_view p : kOptedOutPlugins) {
			if (!p.empty() && plugL == NormalizeLower(p)) {
				return true;
			}
		}
		for (std::string_view r : kOptedOutRaceEdids) {
			if (!r.empty() && edidL == NormalizeLower(r)) {
				return true;
			}
		}
		for (std::string_view pfx : kOptedOutRacePrefixes) {
			const std::string pfxL = NormalizeLower(pfx);
			if (!pfxL.empty() && edidL.rfind(pfxL, 0) == 0) {
				return true;
			}
		}
		return false;
	}
}
