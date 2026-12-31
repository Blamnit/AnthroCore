#pragma once

namespace AnthroCore
{
	struct SliderOffset
	{
		std::string name;
		float value{ 0.0f };  // FO4 f4ee scale: 1.0 = BodySlide 100%
	};

	struct RaceBuildProfile
	{
		std::string archetype{ "neutral" };
		std::string source{ "default" };  // "xml_preset" | "archetype" | "neutral"
		float heightScale{ 1.0f };
		std::vector<SliderOffset> femaleMorphs;
		std::vector<SliderOffset> maleMorphs;
	};

	// Resolves optional per-race height and BodySlide slider offsets:
	//  1) Checks Data/F4SE/Plugins/AnthroCore/presets/<RaceEDID>.xml (standard BodySlide XML preset)
	//  2) Falls back to race-agnostic semantic species archetype (emitting CBBE + FG + BodyTalk sliders)
	//  3) Unknown species resolve cleanly to neutral (1.0 height, empty morph list)
	class BodyBuildManager
	{
	public:
		static BodyBuildManager& GetSingleton()
		{
			static BodyBuildManager instance;
			return instance;
		}

		[[nodiscard]] RaceBuildProfile ResolveForRace(
			std::string_view a_raceEdid,
			std::string_view a_raceFullName,
			float a_globalScale) const;

		// Parses a standard BodySlide XML preset file (<SetSlider name="..." size="big|small" value="..."/>)
		// plus optional <AnthroCore height="..."/> element.
		[[nodiscard]] static bool LoadBodySlideXmlPreset(
			const std::filesystem::path& a_xmlPath,
			RaceBuildProfile& a_outProfile,
			float a_globalScale);
	};
}
