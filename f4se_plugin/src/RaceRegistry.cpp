#include "AuthorOptOut.h"
#include "RaceRegistry.h"

namespace AnthroCore
{
	namespace
	{
		constexpr std::uint32_t kHumanRaceFormID = 0x00013746u;
		constexpr std::int32_t kRaceFlagPlayable = 0x00000001;
		constexpr std::int32_t kRaceFlagChild = 0x00000004;
		constexpr std::uint32_t kStandardBodySlots =
			0x00000008u | 0x00000010u | 0x00000020u | 0x00400000u | 0x00800000u;

		std::string ToLower(std::string_view a_sv)
		{
			std::string out(a_sv);
			for (char& c : out) {
				c = static_cast<char>(std::tolower(static_cast<unsigned char>(c)));
			}
			return out;
		}

		std::string Trim(std::string_view a_sv)
		{
			std::size_t b = 0;
			while (b < a_sv.size() && std::isspace(static_cast<unsigned char>(a_sv[b]))) ++b;
			std::size_t e = a_sv.size();
			while (e > b && std::isspace(static_cast<unsigned char>(a_sv[e - 1]))) --e;
			return std::string(a_sv.substr(b, e - b));
		}

		bool IsBethesdaBaseEsm(std::string_view a_pluginName)
		{
			const std::string low = ToLower(a_pluginName);
			return low == "fallout4.esm" || low == "dlcrobot.esm" ||
				   low == "dlcworkshop01.esm" || low == "dlcworkshop02.esm" || low == "dlcworkshop03.esm" ||
				   low == "dlccoast.esm" || low == "dlcnukaworld.esm";
		}

		bool IsVanillaHeadStem(std::string_view a_modelPath)
		{
			if (a_modelPath.empty()) return true;
			std::string lower = ToLower(a_modelPath);
			std::replace(lower.begin(), lower.end(), '/', '\\');
			const auto slash = lower.find_last_of('\\');
			std::string fn = (slash == std::string::npos) ? lower : lower.substr(slash + 1);
			const auto dot = fn.find_last_of('.');
			if (dot != std::string::npos) fn.resize(dot);

			return fn == "basefemalehead" || fn == "basemalehead" ||
				   fn == "ghoulfemalehead" || fn == "ghoulmalehead" ||
				   fn == "childhead" || fn == "synthgen1head" || fn == "synthgen2head";
		}

		bool UsesHumanSkeleton(const RE::TESRace* a_race)
		{
			for (int g = 0; g < 2; ++g) {
				const char* sk = a_race->skeletonModel[g].model.c_str();
				if (!sk || !sk[0]) continue;
				std::string low = ToLower(sk);
				std::replace(low.begin(), low.end(), '/', '\\');
				if (low.find("characterassets\\skeleton.nif") != std::string::npos) {
					return true;
				}
			}
			return false;
		}

		void ExtractHeadAndEyesPaths(
			const RE::TESRace* a_race,
			int a_sexIdx,
			std::string& a_outHead,
			std::string& a_outEyes)
		{
			a_outHead.clear();
			a_outEyes.clear();
			const auto* frd = a_race->faceRelatedData[a_sexIdx];
			if (!frd || !frd->headParts) {
				return;
			}
			for (const auto* hp : *frd->headParts) {
				if (!hp) continue;
				const char* mdl = hp->model.c_str();
				if (!mdl || !mdl[0]) continue;
				if (hp->type == RE::BGSHeadPart::HeadPartType::kFace && a_outHead.empty()) {
					a_outHead = mdl;
				} else if (hp->type == RE::BGSHeadPart::HeadPartType::kEyes && a_outEyes.empty()) {
					a_outEyes = mdl;
				}
			}
		}

		std::vector<std::uint32_t> DiscoverTailSlotIndices(const RE::TESRace* a_race)
		{
			std::vector<std::uint32_t> slots;
			const auto* skin = a_race->formSkin;
			if (!skin) {
				return slots;
			}
			for (const auto& entry : skin->modelArray) {
				const auto* arma = entry.armorAddon;
				if (!arma) continue;
				const std::uint32_t aux = arma->BGSBipedObjectForm::GetFilledSlots() & ~kStandardBodySlots;
				if (aux == 0) continue;
				for (std::uint32_t bit = 0; bit < 32; ++bit) {
					if (aux & (1u << bit)) {
						if (std::find(slots.begin(), slots.end(), bit) == slots.end()) {
							slots.push_back(bit);
						}
					}
				}
			}
			return slots;
		}
	}

	void RaceRegistry::LoadOptionalConfig()
	{
		const std::filesystem::path iniPath = "Data/F4SE/Plugins/AnthroCore/AnthroCore.ini";
		if (!std::filesystem::exists(iniPath)) {
			F4SE::log::info("No optional AnthroCore.ini found; running 100% zero-config defaults");
			return;
		}

		std::ifstream in(iniPath);
		std::string line;
		while (std::getline(in, line)) {
			const auto hashPos = line.find_first_of("#;");
			if (hashPos != std::string::npos) line.resize(hashPos);
			const auto eq = line.find('=');
			if (eq == std::string::npos) continue;

			const std::string key = ToLower(Trim(std::string_view(line).substr(0, eq)));
			const std::string val = Trim(std::string_view(line).substr(eq + 1));
			const std::string valL = ToLower(val);
			const bool asBool = (valL == "1" || valL == "true" || valL == "yes");

			if (key == "enabletailpowerarmorhide") _config.enableTailPowerArmorHide = asBool;
			else if (key == "enabletailgibhide") _config.enableTailGibHide = asBool;
			else if (key == "enabletailsway") _config.enableTailSway = asBool;
			else if (key == "enableunrefittedheadgearlog") _config.enableUnrefittedHeadgearLog = asBool;
			else if (key == "dumpdiscoveredjson") _config.dumpDiscoveredJson = asBool;
			else if (key == "enablemirrorspeciespicker") _config.enableMirrorSpeciesPicker = asBool;
			else if (key == "enableraceheightscaling") _config.enableRaceHeightScaling = asBool;
			else if (key == "overridebakedraceheights") _config.overrideBakedRaceHeights = asBool;
			else if (key == "enableracebodyoffsets") _config.enableRaceBodyOffsets = asBool;
			else if (key == "bodyoffsetscale") {
				try {
					_config.bodyOffsetScale = std::clamp(std::stof(val), 0.0f, 2.0f);
				} catch (...) {}
			} else if (key == "tailswayamplitudedeg") {
				try {
					_config.tailSwayAmplitudeDeg = std::clamp(std::stof(val), 0.0f, 15.0f);
				} catch (...) {}
			} else if (key == "excluderace" && !val.empty()) {
				_config.excludedRaceEdids.insert(ToLower(val));
			}
		}
		F4SE::log::info(
			"Loaded optional AnthroCore.ini (tailPA={}, tailGib={}, mirrorPicker={}, heightScale={}, overrideBakedHeight={}, bodyOffsets={}, scale={:.2f})",
			_config.enableTailPowerArmorHide, _config.enableTailGibHide, _config.enableMirrorSpeciesPicker,
			_config.enableRaceHeightScaling, _config.overrideBakedRaceHeights, _config.enableRaceBodyOffsets, _config.bodyOffsetScale);
	}

	void RaceRegistry::DiscoverAndPatchAll()
	{
		_races.clear();
		_byFormID.clear();

		auto* dh = RE::TESDataHandler::GetSingleton();
		if (!dh) {
			F4SE::log::error("TESDataHandler unavailable at kGameDataReady");
			return;
		}

		_humanRace = RE::TESForm::GetFormByID<RE::TESRace>(kHumanRaceFormID);
		const auto& raceArray = dh->GetFormArray<RE::TESRace>();

		for (auto* race : raceArray) {
			if (!race || race == _humanRace) continue;
			if ((race->data.flags & kRaceFlagChild) != 0) continue;
			if ((race->data.flags & kRaceFlagPlayable) == 0) continue;
			if (!UsesHumanSkeleton(race)) continue;

			const std::string edid = race->formEditorID.c_str() ? race->formEditorID.c_str() : "";
			const std::string edidL = ToLower(edid);
			std::string pluginName;
			if (const auto* file = race->GetFile(0); file && file->filename[0]) {
				pluginName = file->filename;
			}
			if (edidL.find("child") != std::string::npos) continue;
			if (IsBethesdaBaseEsm(pluginName)) continue;
			if (AuthorOptOut::IsOptedOut(pluginName, edid)) continue;
			if (_config.excludedRaceEdids.contains(edidL)) continue;

			std::string headM, eyesM, headF, eyesF;
			ExtractHeadAndEyesPaths(race, 0, headM, eyesM);
			ExtractHeadAndEyesPaths(race, 1, headF, eyesF);

			const bool customF = !IsVanillaHeadStem(headF);
			const bool customM = !IsVanillaHeadStem(headM);
			if (!customF && !customM) {
				continue;
			}

			auto rec = std::make_unique<DiscoveredRace>();
			rec->race = race;
			rec->formID = race->GetFormID();
			rec->edid = edid;
			rec->pluginName = pluginName;
			rec->headNifFemale = headF;
			rec->eyesNifFemale = eyesF;
			rec->headNifMale = headM;
			rec->eyesNifMale = eyesM;
			rec->tailSlotIndices = DiscoverTailSlotIndices(race);
			const char* fullName = race->GetFullName();
			rec->buildProfile = BodyBuildManager::GetSingleton().ResolveForRace(
				rec->edid,
				fullName ? fullName : "",
				_config.bodyOffsetScale);

			// Strictly opt-in: only mutate TESRace height when EnableRaceHeightScaling = true.
			// Respect author-baked custom heights (non-1.0 ESP height) unless OverrideBakedRaceHeights = true
			// or the user dropped an explicit per-race XML preset.
			if (_config.enableRaceHeightScaling && std::fabs(rec->buildProfile.heightScale - 1.0f) > 1e-3f) {
				const bool forceOverride = _config.overrideBakedRaceHeights || (rec->buildProfile.source == "xml_preset");
				bool appliedAny = false;
				for (int s = 0; s < 2; ++s) {
					const bool isVanillaHeight = std::fabs(race->data.height[s] - 1.0f) <= 0.01f;
					if (forceOverride || isVanillaHeight) {
						race->data.height[s] = rec->buildProfile.heightScale;
						appliedAny = true;
					}
				}
				if (appliedAny) {
					F4SE::log::info(
						"  Applied opt-in height {:.2f} ({}/{}{}) to {} (M={:.2f}, F={:.2f})",
						rec->buildProfile.heightScale, rec->buildProfile.archetype, rec->buildProfile.source,
						_config.overrideBakedRaceHeights ? ", overrideBaked=true" : "",
						rec->edid, race->data.height[0], race->data.height[1]);
				} else {
					F4SE::log::info(
						"  Skipped archetype height scale for {} (author ESP sets M={:.2f}, F={:.2f}; set OverrideBakedRaceHeights=true to override)",
						rec->edid, race->data.height[0], race->data.height[1]);
				}
			}

			if (customF) {
				rec->anatomyFemale = AnalyzeHeadAndEyes(headF, eyesF);
			}
			if (customM) {
				if (ToLower(headM) == ToLower(headF) && ToLower(eyesM) == ToLower(eyesF) && rec->anatomyFemale.valid) {
					rec->anatomyMale = rec->anatomyFemale;
				} else {
					rec->anatomyMale = AnalyzeHeadAndEyes(headM, eyesM);
				}
			}

			const auto& fp = rec->BestAnatomy(true);
			F4SE::log::info(
				"Discovered custom race [{}] {} (0x{:08X}) | eye=({:.2f},{:.2f},{:.2f}) snout+{:.2f} crownZ={:.1f} ears={} tailSlots={}",
				rec->pluginName,
				rec->edid,
				rec->formID,
				0.5f * (std::fabs(fp.eyeL.x) + std::fabs(fp.eyeR.x)),
				0.5f * (fp.eyeL.y + fp.eyeR.y),
				0.5f * (fp.eyeL.z + fp.eyeR.z),
				fp.snoutLengthPastEyes,
				fp.crownZ,
				fp.hasProtrudingEars ? fmt::format("YES({}v,maxZ={:.1f})", fp.earVertCount, fp.earMaxZ) : "no",
				rec->tailSlotIndices.size());

			_byFormID.emplace(rec->formID, rec.get());
			_races.push_back(std::move(rec));
		}

		// Sort alphabetically by display name so the Race Picker is clean and predictable
		std::sort(_races.begin(), _races.end(), [](const auto& a, const auto& b) {
			const char* na = (a->race && a->race->GetFullName() && a->race->GetFullName()[0]) ? a->race->GetFullName() : a->edid.c_str();
			const char* nb = (b->race && b->race->GetFullName() && b->race->GetFullName()[0]) ? b->race->GetFullName() : b->edid.c_str();
			return ToLower(na) < ToLower(nb);
		});

		F4SE::log::info("Zero-config discovery complete: {} custom playable anthro race(s)", _races.size());

		if (_config.dumpDiscoveredJson && !_races.empty()) {
			DumpDiscoveredJson();
		}
	}

	void RaceRegistry::DumpDiscoveredJson() const
	{
		std::error_code ec;
		const std::filesystem::path dir = "Data/F4SE/Plugins/AnthroCore";
		std::filesystem::create_directories(dir, ec);
		std::ofstream out(dir / "discovered_races.json", std::ios::trunc);
		if (!out) return;

		out << "[\n";
		for (std::size_t i = 0; i < _races.size(); ++i) {
			const auto& r = *_races[i];
			const auto& fp = r.BestAnatomy(true);
			out << "  {\n";
			out << "    \"edid\": \"" << r.edid << "\",\n";
			out << "    \"plugin\": \"" << r.pluginName << "\",\n";
			out << "    \"form_id\": \"" << fmt::format("0x{:08X}", r.formID) << "\",\n";
			out << "    \"eye_l\": [" << fp.eyeL.x << ", " << fp.eyeL.y << ", " << fp.eyeL.z << "],\n";
			out << "    \"eye_r\": [" << fp.eyeR.x << ", " << fp.eyeR.y << ", " << fp.eyeR.z << "],\n";
			out << "    \"crown_z\": " << fp.crownZ << ",\n";
			out << "    \"snout_tip_y\": " << fp.snoutTipY << ",\n";
			out << "    \"snout_length\": " << fp.snoutLengthPastEyes << ",\n";
			out << "    \"has_ears\": " << (fp.hasProtrudingEars ? "true" : "false") << ",\n";
			out << "    \"ear_max_z\": " << fp.earMaxZ << ",\n";
			out << "    \"tail_slots\": [";
			for (std::size_t s = 0; s < r.tailSlotIndices.size(); ++s) {
				if (s > 0) out << ", ";
				out << (30u + r.tailSlotIndices[s]);
			}
			out << "]\n";
			out << "  }" << (i + 1 < _races.size() ? "," : "") << "\n";
		}
		out << "]\n";
	}

	const DiscoveredRace* RaceRegistry::FindRace(const RE::TESRace* a_race) const noexcept
	{
		if (!a_race) return nullptr;
		const auto it = _byFormID.find(a_race->GetFormID());
		return it != _byFormID.end() ? it->second : nullptr;
	}
}
