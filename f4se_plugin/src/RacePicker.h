#pragma once

#include "RaceRegistry.h"

namespace AnthroCore
{
	// Manages the MQ101 post-mirror Nate/Nora species picker and safe in-game race switching:
	//   1) When MQ101's initial bathroom mirror ("LooksMenu") opens, displays a blocking modal
	//      heads-up explaining that appearing Human right now is intentional and to ONLY pick
	//      Male/Female and press Done (with a Stay Human opt-out).
	//   2) Immediately after Mirror #1 closes (once MQ101 finishes locking voice/ActiveSpouse
	//      and tears down TrackMirrorGenderSwitch), prompts for Player species and Spouse
	//      species via native scrollable MessageMenuManager dialogs.
	//   3) Swaps both actors safely (native setrace + in-place headpart alignment + Reset3D),
	//      then reopens clean non-MQ101 LooksMenu (`slm 14 1`, which has no Change Sex button).
	class RacePicker :
		public RE::BSTEventSink<RE::MenuOpenCloseEvent>
	{
	public:
		static RacePicker& GetSingleton()
		{
			static RacePicker instance;
			return instance;
		}

		void InstallSink();
		void CheckForConflictingPlayerEsps();
		void ResetSessionState();
		void UpdateOnMainThread(float a_delta);

		// F4SE Cosave (.f4se) serialization callbacks so chosen species survive save/reload,
		// load-order shifts, Power Armor exits, and third-party transformation reverts.
		void OnCosaveSave(const F4SE::SerializationInterface* a_intfc);
		void OnCosaveLoad(const F4SE::SerializationInterface* a_intfc);
		void OnCosaveRevert(const F4SE::SerializationInterface* a_intfc);

		// Can also be triggered manually via Papyrus (`AnthroCore_Native.OpenSpeciesPicker()`)
		void OpenStandalonePlayerPicker();
		void ClearPersistedSpecies();

		// RE::BSTEventSink<RE::MenuOpenCloseEvent>
		RE::BSEventNotifyControl ProcessEvent(
			const RE::MenuOpenCloseEvent& a_event,
			RE::BSTEventSource<RE::MenuOpenCloseEvent>* a_source) override;

	private:
		enum class Stage : std::uint8_t
		{
			kIdle = 0,
			kWaitAfterMirrorClose,
			kPickPlayerSpecies,
			kPickSpouseSpecies,
			kWaitFor3DReloadThenReframeCamera,
			kWaitForCameraSettleThenReopenLooksMenu,
			kWaitForReopenedLooksMenuClose,
			kRestoreAfterReopenedLooksMenu,
			kDoneForMQ101,
		};

		RacePicker() = default;

		[[nodiscard]] bool IsInMQ101MirrorWindow() const;
		void ShowConflictWarningIfNeeded();
		void ShowMQ101MirrorHeadsUp();
		void ShowSpeciesPage(bool a_forSpouse, std::size_t a_pageIdx, bool a_forceFallbackPaging = false);
		void ApplyChosenSpecies();
		void ReframePlayerAndCameraForLooksMenu();
		void EnforceFrontCameraInLooksMenu();
		void RestorePlayerControlsAndCamera();
		void CenterShoulderOffsetForLooksMenu();
		void RestoreShoulderOffsetAfterLooksMenu();
		void TickRaceIntegrityWatchdog(float a_delta);
		void ApplyRaceToActor(RE::Actor* a_actor, RE::TESRace* a_targetRace, bool a_isPlayer, bool a_resetFaceGen);
		[[nodiscard]] RE::Actor* FindLiveMQ101Spouse(bool a_playerIsFemale) const;

		std::mutex _mutex;
		Stage _stage{ Stage::kIdle };
		bool _sinkInstalled{ false };
		bool _headsUpShownThisSession{ false };
		bool _userSkippedMQ101{ false };
		bool _pickerDisabledForLaunch{ false };
		bool _conflictWarningShown{ false };
		bool _standaloneMode{ false };
		bool _reopenLooksMenuAfterSwap{ false };
		bool _reopenedLooksMenuOpened{ false };
		bool _needsPostOpenCameraSnap{ false };
		bool _transitionInputLocked{ false };
		bool _hasSavedOverShoulderX{ false };
		bool _hasSavedCamNodeAnims{ false };
		bool _savedCamNodeAnims{ true };
		bool _hasMirrorCloseAnchor{ false };
		float _savedOverShoulderX{ 0.0f };
		float _delayTimer{ 0.0f };
		float _mirrorExitElapsed{ 0.0f };
		float _mirrorPostClearTimer{ 0.0f };
		float _watchdogPollTimer{ 0.0f };
		float _watchdogCooldown{ 0.0f };
		std::uint8_t _watchdogRetries{ 0 };
		RE::NiPoint3 _mirrorClosePos{};
		float _mirrorCloseYaw{ 0.0f };

		struct BaseNpcSnapshot
		{
			RE::TESRace* formRace{ nullptr };
			RE::TESRace* originalRace{ nullptr };
			RE::BGSTextureSet* faceDetails{ nullptr };
			RE::BGSHeadPart** origHeadPartsPtr{ nullptr };
			std::vector<RE::BGSHeadPart*> headParts;
		};

		std::vector<std::string> _conflictingPlayerEspLines;
		BaseNpcSnapshot _origPlayerSnapshot;
		BaseNpcSnapshot _origSpouseMaleSnapshot;
		BaseNpcSnapshot _origSpouseFemaleSnapshot;
		RE::TESRace* _selectedPlayerRace{ nullptr };
		RE::TESRace* _selectedSpouseRace{ nullptr };
		std::uint32_t _persistedPlayerRaceFormID{ 0 };
		std::uint32_t _persistedSpouseRaceFormID{ 0 };

		// Pending UI action queued from MessageMenuManager callback -> executed safely on main thread
		std::function<void()> _pendingMainThreadAction;
	};
}
