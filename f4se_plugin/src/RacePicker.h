#pragma once

#include "RaceRegistry.h"

namespace AnthroCore
{
	// Native Fallout 4 LooksMenuEvent (fires when entering/exiting the Body tab in LooksMenu)
	struct LooksMenuEvent
	{
		enum class EventType : std::int32_t
		{
			kStartBodyEdit = 10,
			kEndBodyEdit = 11,
		};

		EventType type;
	};

	// Native Fallout 4 LooksMenuEventHelper singleton (1.10.163.0 RVA 0x5A675A0 -> REL::ID(388003))
	class LooksMenuEventHelper :
		public RE::BSTSingletonSDM<LooksMenuEventHelper>,
		public RE::BSTEventSource<LooksMenuEvent>
	{
	public:
		[[nodiscard]] static LooksMenuEventHelper* GetSingleton()
		{
			REL::Relocation<LooksMenuEventHelper**> singleton{ REL::ID(388003) };
			return singleton.address() ? *singleton : nullptr;
		}
	};

	// Manages the MQ101 post-mirror Nate/Nora species picker and safe in-game race switching:
	//   1) When MQ101's initial bathroom mirror ("LooksMenu") opens, displays a blocking modal
	//      heads-up explaining that appearing Human right now is intentional and to ONLY pick
	//      Male/Female and press Done (with a Stay Human opt-out).
	//   2) Immediately after Mirror #1 closes (once MQ101 finishes locking voice/ActiveSpouse
	//      and tears down TrackMirrorGenderSwitch), prompts for Player species and Spouse
	//      species via native scrollable MessageMenuManager dialogs.
	//   3) Swaps both actors safely (native Actor::SwitchRace + headpart alignment + Reset3D),
	//      then reopens clean post-mirror LooksMenu (`slm 14 1`, no Change Sex) with smooth
	//      Body-tab camera swing and an optional post-player Spouse customization flow.
	class RacePicker :
		public RE::BSTEventSink<RE::MenuOpenCloseEvent>,
		public RE::BSTEventSink<LooksMenuEvent>
	{
	public:
		static RacePicker& GetSingleton()
		{
			static RacePicker instance;
			return instance;
		}

		void InstallSink();
		void CheckForConflictingPlayerEsps();
		void ResetSessionState(bool a_isNewGame = false);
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

		// RE::BSTEventSink<LooksMenuEvent>
		RE::BSEventNotifyControl ProcessEvent(
			const LooksMenuEvent& a_event,
			RE::BSTEventSource<LooksMenuEvent>* a_source) override;

	private:
		enum class Stage : std::uint8_t
		{
			kIdle = 0,
			kWaitAfterMirrorClose,
			kWaitForAltStartSettle,
			kPickPlayerSpecies,
			kPickSpouseSpecies,
			kWaitFor3DReloadThenReframeCamera,
			kWaitForCameraSettleThenReopenLooksMenu,
			kWaitForReopenedLooksMenuClose,
			kRestoreAfterReopenedLooksMenu,
			kOfferSpouseCustomize,
			kWaitForSpouseLooksMenuClose,
			kDoneForMQ101,
		};

		RacePicker() = default;

		[[nodiscard]] bool IsInMQ101MirrorWindow() const;
		void ShowConflictWarningIfNeeded();
		void ShowMQ101MirrorHeadsUp();
		void ShowAltStartHeadsUp();
		void ShowAltStartPickerPrompt();
		void ShowSpeciesPage(bool a_forSpouse, std::size_t a_pageIdx, bool a_forceFallbackPaging = false);
		void ApplyChosenSpecies();
		void ReframePlayerAndCameraForLooksMenu();
		void EnforceFrontCameraInLooksMenu();
		void UpdatePlayerBodyCameraSwing(float a_delta);
		void RestorePlayerControlsAndCamera();
		void ShowSpouseCustomizePrompt();
		void StageSpouseForLooksMenu();
		void PinSpouseFreeCamera();
		void ApplySpouseBodyEditView(bool a_entering);
		void EnforceSpouseLooksMenuView();
		void RestoreAfterSpouseLooksMenu();
		void CenterShoulderOffsetForLooksMenu();
		void RestoreShoulderOffsetAfterLooksMenu();
		void TickRaceIntegrityWatchdog(float a_delta);
		void ApplyRaceToActor(RE::Actor* a_actor, RE::TESRace* a_targetRace, bool a_isPlayer, bool a_resetFaceGen);
		[[nodiscard]] RE::Actor* FindLiveMQ101Spouse(bool a_playerIsFemale) const;

		std::mutex _mutex;
		Stage _stage{ Stage::kIdle };
		bool _sinkInstalled{ false };
		bool _looksEventSinkInstalled{ false };
		bool _bodyEditActive{ false };
		float _bodyCamBlend{ 0.0f };
		bool _headsUpShownThisSession{ false };
		bool _userSkippedMQ101{ false };
		bool _isFreshNewGame{ false };
		bool _altStartHeadsUpShown{ false };
		bool _altStartSkipped{ false };
		bool _altStartWaitExitSanctuary{ false };
		bool _altStartSawTerminal{ false };
		bool _pickerDisabledForLaunch{ false };
		bool _conflictWarningShown{ false };
		bool _standaloneMode{ false };
		bool _reopenLooksMenuAfterSwap{ false };
		bool _reopenedLooksMenuOpened{ false };
		bool _needsPostOpenCameraSnap{ false };
		bool _spouseLooksMenuOpened{ false };
		bool _spouseAiPaused{ false };
		bool _playerHiddenForSpouse{ false };
		bool _wasThirdPersonBeforeSpouse{ false };
		bool _transitionInputLocked{ false };
		bool _hasSavedOverShoulderX{ false };
		bool _hasSavedCamNodeAnims{ false };
		bool _savedCamNodeAnims{ true };
		bool _hasSavedFreeCamSpeeds{ false };
		bool _hasMirrorCloseAnchor{ false };
		bool _hasPlayerLooksMenuSpot{ false };
		bool _hasPlayerLooksMenuCamPos{ false };
		float _savedOverShoulderX{ 0.0f };
		float _savedFreeCamTransSpeed{ 10.0f };
		float _savedFreeCamRotSpeed{ 3.0f };
		float _delayTimer{ 0.0f };
		float _mirrorExitElapsed{ 0.0f };
		float _mirrorPostClearTimer{ 0.0f };
		float _watchdogPollTimer{ 0.0f };
		float _watchdogCooldown{ 0.0f };
		std::uint8_t _watchdogRetries{ 0 };
		RE::NiPoint3 _mirrorClosePos{};
		float _mirrorCloseYaw{ 0.0f };
		RE::NiPoint3 _playerLooksMenuPos{};
		float _playerLooksMenuYaw{ 0.0f };
		RE::NiPoint3 _playerLooksMenuCamPos{};
		std::uint32_t _spouseActorFormID{ 0 };
		RE::NiPoint3 _savedSpousePos{};
		float _savedSpouseYaw{ 0.0f };
		RE::NiPoint3 _savedPlayerPosForSpouse{};
		float _savedPlayerYawForSpouse{ 0.0f };
		RE::NiPoint3 _spouseBaseSpot{};
		float _spouseBaseYaw{ 0.0f };
		RE::NiPoint3 _spouseBaseCamPos{};
		RE::NiPoint3 _spouseCamPos{};
		float _spouseCamYaw{ 0.0f };
		RE::BGSKeyword* _savedSpouseAnimFlavor{ nullptr };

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
