#pragma once

#include "BodyBuildManager.h"
#include "NifAnatomy.h"

namespace AnthroCore
{
	struct CoreConfig
	{
		bool enableArmaWhitelist{ true };
		bool enableTailPowerArmorHide{ true };
		bool enableTailGibHide{ true };
		bool enableTailSway{ true };
		bool enableUnrefittedHeadgearLog{ true };
		bool dumpDiscoveredJson{ true };
		// MQ101 post-mirror Nate/Nora species picker (shows blocking heads-up at Mirror #1,
		// then prompts Player + Spouse species after Mirror #1 closes and reopens clean LooksMenu)
		bool enableMirrorSpeciesPicker{ true };
		// Strictly OPT-IN per-race body build & height offsets (disabled by default)
		bool enableRaceHeightScaling{ false };
		bool enableRaceBodyOffsets{ false };
		float bodyOffsetScale{ 1.0f };
		float tailSwayAmplitudeDeg{ 3.5f };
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

		AnatomicalFingerprint anatomyFemale;
		AnatomicalFingerprint anatomyMale;

		// Auto-discovered auxiliary biped slot indices (0..31, where slotNum = 30 + idx, e.g. 28 => Slot 58)
		std::vector<std::uint32_t> tailSlotIndices;

		// Optional resolved build profile (populated for query/BodyGen; only mutates height if opted in)
		RaceBuildProfile buildProfile;

		[[nodiscard]] const AnatomicalFingerprint& BestAnatomy(bool a_isFemale) const noexcept
		{
			if (a_isFemale && anatomyFemale.valid) return anatomyFemale;
			if (!a_isFemale && anatomyMale.valid) return anatomyMale;
			return anatomyFemale.valid ? anatomyFemale : anatomyMale;
		}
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
		void DiscoverAndPatchAll();

		[[nodiscard]] const CoreConfig& GetConfig() const noexcept { return _config; }
		[[nodiscard]] const DiscoveredRace* FindRace(const RE::TESRace* a_race) const noexcept;
		[[nodiscard]] const std::vector<std::unique_ptr<DiscoveredRace>>& GetAllRaces() const noexcept { return _races; }
		[[nodiscard]] std::size_t GetRaceCount() const noexcept { return _races.size(); }
		[[nodiscard]] std::uint32_t GetPatchedArmaCount() const noexcept { return _patchedArmaCount; }
		[[nodiscard]] RE::TESRace* GetHumanRace() const noexcept { return _humanRace; }

	private:
		RaceRegistry() = default;

		void RunNonClobberingArmaWhitelist();
		void DumpDiscoveredJson() const;

		CoreConfig _config;
		RE::TESRace* _humanRace{ nullptr };
		std::vector<std::unique_ptr<DiscoveredRace>> _races;
		std::unordered_map<std::uint32_t, const DiscoveredRace*> _byFormID;
		std::uint32_t _patchedArmaCount{ 0 };
	};
}
