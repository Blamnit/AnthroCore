#pragma once

#include "RaceRegistry.h"

namespace AnthroCore
{
	class RuntimeController :
		public RE::BSTEventSink<RE::TESEquipEvent>,
		public RE::BSTEventSink<RE::TESDeathEvent>
	{
	public:
		static RuntimeController& GetSingleton()
		{
			static RuntimeController instance;
			return instance;
		}

		void InstallSinks();
		void ClearRuntimeState();
		void UpdateOnMainThread(float a_delta);

		// Papyrus-exposed overrides
		void SetManualTailHidden(std::uint32_t a_actorFormID, bool a_hidden);
		[[nodiscard]] bool IsManualTailHidden(std::uint32_t a_actorFormID) const;

		// Event sinks
		RE::BSEventNotifyControl ProcessEvent(
			const RE::TESEquipEvent& a_event,
			RE::BSTEventSource<RE::TESEquipEvent>* a_source) override;

		RE::BSEventNotifyControl ProcessEvent(
			const RE::TESDeathEvent& a_event,
			RE::BSTEventSource<RE::TESDeathEvent>* a_source) override;

	private:
		RuntimeController() = default;

		void UpdateActor(RE::Actor* a_actor, float a_timeSec);
		void InspectEquippedHeadgear(RE::Actor* a_actor, const DiscoveredRace& a_race);

		mutable std::mutex _mutex;
		std::unordered_set<std::uint32_t> _manualTailHidden;
		std::unordered_set<std::uint64_t> _loggedUnrefittedPairs;
		float _elapsedSec{ 0.0f };
		float _npcSweepAccum{ 0.0f };
		bool _sinksInstalled{ false };
	};
}
