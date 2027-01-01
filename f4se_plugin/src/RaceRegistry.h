#pragma once

#include "BodyBuildManager.h"

namespace AnthroCore
{
	struct CoreConfig
	{
		bool enableTailPowerArmorHide{ true };
		bool enableTailGibHide{ true };
		bool enableUnrefittedHeadgearLog{ true };
		bool dumpDiscoveredJson{ true };
		// MQ101 post-mirror Nate/Nora species picker (shows blocking heads-up at Mirror #1,
		// then prompts Player + Spouse species after Mirror #1 closes and reopens clean LooksMenu)
		bool enableMirrorSpeciesPicker{ true };
		// Ensure discovered adult custom races carry ActorTypeHuman / ActorTypeNPC keywords
		bool enableHumanKeywordPatch{ true };
		// Auto-generate Data/NAF/AnthroCore_raceData.xml (and Data/AAF/ if present) for NAF/AAF
		bool generateNafAafRaceDataXml{ true };
		// Strictly OPT-IN per-race body build & height offsets (disabled by default)
		bool enableRaceHeightScaling{ false };
		bool overrideBakedRaceHeights{ false };
		bool enableRaceBodyOffsets{ false };
		float bodyOffsetScale{ 1.0f };
		std::unordered_set<std::string> excludedRaceEdids;
	};

	struct DiscoveredRace
	{
		RE::TESRace* race{ nullptr };
		std::uint32_t formID{ 0 };
		std::string edid;
		std::string pluginName;

		std::string headNifFemale;
		std::string eyesNifFemale;
		std::string headNifMale;
		std::string eyesNifMale;

		// Auto-discovered auxiliary biped slot indices (0..31, where slotNum = 30 + idx, e.g. 28 => Slot 58)
		std::vector<std::uint32_t> tailSlotIndices;

		// Optional resolved build profile (populated for query/BodyGen; only mutates height if opted in)
		RaceBuildProfile buildProfile;
	};

	class RaceRegistry
	{
	public:
		static RaceRegistry& GetSingleton()
		{
			static RaceRegistry instance;
			return instance;
		}

		void LoadOptionalConfig();
		bool SaveConfig() const;
		void DiscoverAndPatchAll();

		[[nodiscard]] const CoreConfig& GetConfig() const noexcept { return _config; }
		[[nodiscard]] CoreConfig& GetMutableConfig() noexcept { return _config; }
		[[nodiscard]] const DiscoveredRace* FindRace(const RE::TESRace* a_race) const noexcept;
		[[nodiscard]] const std::vector<std::unique_ptr<DiscoveredRace>>& GetAllRaces() const noexcept { return _races; }
		[[nodiscard]] std::size_t GetRaceCount() const noexcept { return _races.size(); }
		[[nodiscard]] std::size_t GetLinkedHeadgearArmaCount() const noexcept { return _linkedHeadgearArmas; }
		[[nodiscard]] std::size_t GetLinkedHeadgearArmoCount() const noexcept { return _linkedHeadgearArmos; }
		[[nodiscard]] std::size_t GetPatchedHumanKeywordCount() const noexcept { return _patchedHumanKeywords; }
		[[nodiscard]] bool IsNafXmlWritten() const noexcept { return _nafXmlWritten; }
		[[nodiscard]] bool IsAafXmlWritten() const noexcept { return _aafXmlWritten; }
		[[nodiscard]] bool WasNafAafXmlUpdatedThisBoot() const noexcept { return _nafAafXmlUpdatedThisBoot; }
		[[nodiscard]] RE::TESRace* GetHumanRace() const noexcept { return _humanRace; }

	private:
		RaceRegistry() = default;

		void DumpDiscoveredJson() const;
		void LinkRefittedHeadgearManifests();
		void PatchHumanRaceKeywords();
		void GenerateNafAafRaceDataXml();

		CoreConfig _config;
		RE::TESRace* _humanRace{ nullptr };
		std::vector<std::unique_ptr<DiscoveredRace>> _races;
		std::unordered_map<std::uint32_t, const DiscoveredRace*> _byFormID;
		std::size_t _linkedHeadgearArmas{ 0 };
		std::size_t _linkedHeadgearArmos{ 0 };
		std::size_t _patchedHumanKeywords{ 0 };
		bool _nafXmlWritten{ false };
		bool _aafXmlWritten{ false };
		bool _nafAafXmlUpdatedThisBoot{ false };
	};
}
