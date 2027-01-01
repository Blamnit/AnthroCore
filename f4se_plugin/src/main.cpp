#include "RacePicker.h"
#include "RaceRegistry.h"
#include "RuntimeController.h"

namespace
{
	struct PlayerUpdateHook
	{
		static void Thunk(RE::PlayerCharacter* a_this, float a_delta)
		{
			_original(a_this, a_delta);
			AnthroCore::RacePicker::GetSingleton().UpdateOnMainThread(a_delta);
			AnthroCore::RuntimeController::GetSingleton().UpdateOnMainThread(a_delta);
		}

		static inline REL::Relocation<decltype(Thunk)> _original;

		static void Install()
		{
			REL::Relocation<std::uintptr_t> vtbl{ RE::PlayerCharacter::VTABLE[0] };
			_original = vtbl.write_vfunc(0x0CF, Thunk);
			F4SE::log::info("Installed PlayerCharacter::Update vtable hook (slot 0x0CF)");
		}
	};

	// --- Papyrus Native Bindings (Scriptname AnthroCore_Native) ---
	bool Papyrus_IsLoaded(std::monostate)
	{
		return true;
	}

	std::int32_t Papyrus_GetDiscoveredRaceCount(std::monostate)
	{
		return static_cast<std::int32_t>(AnthroCore::RaceRegistry::GetSingleton().GetRaceCount());
	}

	bool Papyrus_IsAnthroActor(std::monostate, RE::Actor* a_actor)
	{
		if (!a_actor) return false;
		return AnthroCore::RaceRegistry::GetSingleton().FindRace(a_actor->race) != nullptr;
	}

	float Papyrus_GetSnoutLength(std::monostate, RE::Actor* a_actor)
	{
		if (!a_actor) return 0.0f;
		const auto* dr = AnthroCore::RaceRegistry::GetSingleton().FindRace(a_actor->race);
		return dr ? dr->BestAnatomy(true).snoutLengthPastEyes : 0.0f;
	}

	float Papyrus_GetEyeHeightZ(std::monostate, RE::Actor* a_actor)
	{
		if (!a_actor) return 3.25f;
		const auto* dr = AnthroCore::RaceRegistry::GetSingleton().FindRace(a_actor->race);
		if (!dr) return 3.25f;
		const auto& fp = dr->BestAnatomy(true);
		return 0.5f * (fp.eyeL.z + fp.eyeR.z);
	}

	std::int32_t Papyrus_GetPrimaryTailSlot(std::monostate, RE::Actor* a_actor)
	{
		if (!a_actor) return -1;
		const auto* dr = AnthroCore::RaceRegistry::GetSingleton().FindRace(a_actor->race);
		if (!dr || dr->tailSlotIndices.empty()) return -1;
		return static_cast<std::int32_t>(30u + dr->tailSlotIndices.front());
	}

	void Papyrus_SetTailHidden(std::monostate, RE::Actor* a_actor, bool a_hidden)
	{
		if (!a_actor) return;
		AnthroCore::RuntimeController::GetSingleton().SetManualTailHidden(a_actor->GetFormID(), a_hidden);
	}

	bool Papyrus_IsRaceBodyOffsetsEnabled(std::monostate)
	{
		return AnthroCore::RaceRegistry::GetSingleton().GetConfig().enableRaceBodyOffsets;
	}

	RE::BSFixedString Papyrus_GetRaceArchetype(std::monostate, RE::Actor* a_actor)
	{
		if (!a_actor) return "neutral";
		const auto* dr = AnthroCore::RaceRegistry::GetSingleton().FindRace(a_actor->race);
		return dr ? RE::BSFixedString(dr->buildProfile.archetype) : RE::BSFixedString("neutral");
	}

	float Papyrus_GetRaceHeightScale(std::monostate, RE::Actor* a_actor)
	{
		if (!a_actor) return 1.0f;
		const auto* dr = AnthroCore::RaceRegistry::GetSingleton().FindRace(a_actor->race);
		return dr ? dr->buildProfile.heightScale : 1.0f;
	}

	std::vector<RE::BSFixedString> Papyrus_GetRaceMorphNames(std::monostate, RE::Actor* a_actor, bool a_isFemale)
	{
		std::vector<RE::BSFixedString> out;
		if (!a_actor) return out;
		const auto& reg = AnthroCore::RaceRegistry::GetSingleton();
		const auto* dr = reg.FindRace(a_actor->race);
		if (!dr) return out;
		const bool allow = reg.GetConfig().enableRaceBodyOffsets || (dr->buildProfile.source == "xml_preset");
		if (!allow) return out;
		const auto& list = a_isFemale ? dr->buildProfile.femaleMorphs : dr->buildProfile.maleMorphs;
		out.reserve(list.size());
		for (const auto& m : list) {
			out.emplace_back(m.name);
		}
		return out;
	}

	std::vector<float> Papyrus_GetRaceMorphValues(std::monostate, RE::Actor* a_actor, bool a_isFemale)
	{
		std::vector<float> out;
		if (!a_actor) return out;
		const auto& reg = AnthroCore::RaceRegistry::GetSingleton();
		const auto* dr = reg.FindRace(a_actor->race);
		if (!dr) return out;
		const bool allow = reg.GetConfig().enableRaceBodyOffsets || (dr->buildProfile.source == "xml_preset");
		if (!allow) return out;
		const auto& list = a_isFemale ? dr->buildProfile.femaleMorphs : dr->buildProfile.maleMorphs;
		out.reserve(list.size());
		for (const auto& m : list) {
			out.push_back(m.value);
		}
		return out;
	}

	void Papyrus_OpenSpeciesPicker(std::monostate)
	{
		AnthroCore::RacePicker::GetSingleton().OpenStandalonePlayerPicker();
	}

	void Papyrus_ClearSavedSpecies(std::monostate)
	{
		AnthroCore::RacePicker::GetSingleton().ClearPersistedSpecies();
	}

	void F4SEAPI OnCosaveSave(const F4SE::SerializationInterface* a_intfc)
	{
		AnthroCore::RacePicker::GetSingleton().OnCosaveSave(a_intfc);
	}

	void F4SEAPI OnCosaveLoad(const F4SE::SerializationInterface* a_intfc)
	{
		AnthroCore::RacePicker::GetSingleton().OnCosaveLoad(a_intfc);
	}

	void F4SEAPI OnCosaveRevert(const F4SE::SerializationInterface* a_intfc)
	{
		AnthroCore::RacePicker::GetSingleton().OnCosaveRevert(a_intfc);
	}

	bool F4SEAPI RegisterPapyrusFunctions(RE::BSScript::IVirtualMachine* a_vm)
	{
		if (!a_vm) return false;
		constexpr auto kScript = "AnthroCore_Native";
		a_vm->BindNativeMethod(kScript, "IsLoaded", Papyrus_IsLoaded, true);
		a_vm->BindNativeMethod(kScript, "GetDiscoveredRaceCount", Papyrus_GetDiscoveredRaceCount, true);
		a_vm->BindNativeMethod(kScript, "IsAnthroActor", Papyrus_IsAnthroActor, true);
		a_vm->BindNativeMethod(kScript, "GetSnoutLength", Papyrus_GetSnoutLength, true);
		a_vm->BindNativeMethod(kScript, "GetEyeHeightZ", Papyrus_GetEyeHeightZ, true);
		a_vm->BindNativeMethod(kScript, "GetPrimaryTailSlot", Papyrus_GetPrimaryTailSlot, true);
		a_vm->BindNativeMethod(kScript, "SetTailHidden", Papyrus_SetTailHidden, true);
		a_vm->BindNativeMethod(kScript, "IsRaceBodyOffsetsEnabled", Papyrus_IsRaceBodyOffsetsEnabled, true);
		a_vm->BindNativeMethod(kScript, "GetRaceArchetype", Papyrus_GetRaceArchetype, true);
		a_vm->BindNativeMethod(kScript, "GetRaceHeightScale", Papyrus_GetRaceHeightScale, true);
		a_vm->BindNativeMethod(kScript, "GetRaceMorphNames", Papyrus_GetRaceMorphNames, true);
		a_vm->BindNativeMethod(kScript, "GetRaceMorphValues", Papyrus_GetRaceMorphValues, true);
		a_vm->BindNativeMethod(kScript, "OpenSpeciesPicker", Papyrus_OpenSpeciesPicker, true);
		a_vm->BindNativeMethod(kScript, "ClearSavedSpecies", Papyrus_ClearSavedSpecies, true);
		F4SE::log::info("Registered AnthroCore_Native Papyrus bindings");
		return true;
	}

	void OnF4SEMessage(F4SE::MessagingInterface::Message* a_msg)
	{
		if (!a_msg) return;
		switch (a_msg->type) {
		case F4SE::MessagingInterface::kPreLoadGame:
		case F4SE::MessagingInterface::kNewGame:
			AnthroCore::RacePicker::GetSingleton().ResetSessionState();
			AnthroCore::RuntimeController::GetSingleton().ClearRuntimeState();
			break;
		case F4SE::MessagingInterface::kGameDataReady:
			AnthroCore::RaceRegistry::GetSingleton().LoadOptionalConfig();
			AnthroCore::RaceRegistry::GetSingleton().DiscoverAndPatchAll();
			AnthroCore::RacePicker::GetSingleton().InstallSink();
			AnthroCore::RacePicker::GetSingleton().CheckForConflictingPlayerEsps();
			AnthroCore::RuntimeController::GetSingleton().InstallSinks();
			PlayerUpdateHook::Install();
			break;
		default:
			break;
		}
	}

	void SetupLogger()
	{
		auto path = F4SE::log::log_directory();
		if (!path) return;
		*path /= "AnthroCore.log";
		auto sink = std::make_shared<spdlog::sinks::basic_file_sink_mt>(path->string(), true);
		auto log = std::make_shared<spdlog::logger>("global", std::move(sink));
		log->set_level(spdlog::level::info);
		log->flush_on(spdlog::level::info);
		spdlog::set_default_logger(std::move(log));
		spdlog::set_pattern("[%H:%M:%S.%e] [%l] %v");
	}
}

extern "C" __declspec(dllexport) bool F4SEAPI F4SEPlugin_Query(
	const F4SE::QueryInterface* a_f4se,
	F4SE::PluginInfo* a_info)
{
	SetupLogger();

	a_info->infoVersion = F4SE::PluginInfo::kVersion;
	a_info->name = "AnthroCore";
	a_info->version = 1;

	if (a_f4se->IsEditor()) {
		F4SE::log::critical("Editor mode is not supported");
		return false;
	}

	const auto ver = a_f4se->RuntimeVersion();
	if (ver < F4SE::RUNTIME_1_10_163) {
		F4SE::log::critical("Unsupported Fallout 4 runtime version {}", ver.string());
		return false;
	}
	return true;
}

extern "C" __declspec(dllexport) bool F4SEAPI F4SEPlugin_Load(const F4SE::LoadInterface* a_f4se)
{
	F4SE::Init(a_f4se);
	F4SE::log::info("AnthroCore F4SE plugin v0.1.0 loading (runtime {})", a_f4se->RuntimeVersion().string());

	if (const auto* messaging = F4SE::GetMessagingInterface()) {
		messaging->RegisterListener(OnF4SEMessage);
	} else {
		F4SE::log::critical("Failed to acquire F4SE MessagingInterface");
		return false;
	}

	if (const auto* papyrus = F4SE::GetPapyrusInterface()) {
		if (!papyrus->Register(RegisterPapyrusFunctions)) {
			F4SE::log::critical("Failed to register AnthroCore_Native Papyrus functions");
			return false;
		}
	} else {
		F4SE::log::critical("Failed to acquire F4SE PapyrusInterface");
		return false;
	}

	if (const auto* ser = F4SE::GetSerializationInterface()) {
		ser->SetUniqueID('ANTH');
		ser->SetSaveCallback(OnCosaveSave);
		ser->SetLoadCallback(OnCosaveLoad);
		ser->SetRevertCallback(OnCosaveRevert);
		F4SE::log::info("Registered F4SE cosave serialization callbacks ('ANTH')");
	} else {
		F4SE::log::warn("F4SE SerializationInterface unavailable; cosave species guard disabled");
	}

	F4SE::log::info("AnthroCore F4SE plugin loaded successfully");
	return true;
}
