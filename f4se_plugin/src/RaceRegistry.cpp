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

		std::string EscapeJson(std::string_view a_sv)
		{
			std::string out;
			out.reserve(a_sv.size() + 8);
			for (char c : a_sv) {
				if (c == '\\' || c == '"') {
					out.push_back('\\');
				}
				out.push_back(c);
			}
			return out;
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
			else if (key == "enableunrefittedheadgearlog") _config.enableUnrefittedHeadgearLog = asBool;
			else if (key == "dumpdiscoveredjson") _config.dumpDiscoveredJson = asBool;
			else if (key == "enablemirrorspeciespicker") _config.enableMirrorSpeciesPicker = asBool;
			else if (key == "enablehumankeywordpatch") _config.enableHumanKeywordPatch = asBool;
			else if (key == "generatenafaafracedataxml") _config.generateNafAafRaceDataXml = asBool;
			else if (key == "enableraceheightscaling") _config.enableRaceHeightScaling = asBool;
			else if (key == "overridebakedraceheights") _config.overrideBakedRaceHeights = asBool;
			else if (key == "enableracebodyoffsets") _config.enableRaceBodyOffsets = asBool;
			else if (key == "bodyoffsetscale") {
				try {
					_config.bodyOffsetScale = std::clamp(std::stof(val), 0.0f, 2.0f);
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

	bool RaceRegistry::SaveConfig() const
	{
		std::error_code ec;
		const std::filesystem::path dir = "Data/F4SE/Plugins/AnthroCore";
		std::filesystem::create_directories(dir, ec);
		std::ofstream out(dir / "AnthroCore.ini", std::ios::trunc);
		if (!out) {
			F4SE::log::error("Failed to write Data/F4SE/Plugins/AnthroCore/AnthroCore.ini");
			return false;
		}
		auto b = [](bool v) { return v ? "true" : "false"; };
		out << "# AnthroCore.ini (saved via AnthroCore in-game menu)\n\n";
		out << "EnableTailPowerArmorHide = " << b(_config.enableTailPowerArmorHide) << "\n";
		out << "EnableTailGibHide = " << b(_config.enableTailGibHide) << "\n";
		out << "EnableUnrefittedHeadgearLog = " << b(_config.enableUnrefittedHeadgearLog) << "\n";
		out << "DumpDiscoveredJson = " << b(_config.dumpDiscoveredJson) << "\n";
		out << "EnableMirrorSpeciesPicker = " << b(_config.enableMirrorSpeciesPicker) << "\n";
		out << "EnableHumanKeywordPatch = " << b(_config.enableHumanKeywordPatch) << "\n";
		out << "GenerateNafAafRaceDataXml = " << b(_config.generateNafAafRaceDataXml) << "\n\n";
		out << "# Parked / Opt-in BodySlide & Height settings\n";
		out << "EnableRaceHeightScaling = " << b(_config.enableRaceHeightScaling) << "\n";
		out << "OverrideBakedRaceHeights = " << b(_config.overrideBakedRaceHeights) << "\n";
		out << "EnableRaceBodyOffsets = " << b(_config.enableRaceBodyOffsets) << "\n";
		out << "BodyOffsetScale = " << fmt::format("{:.2f}", _config.bodyOffsetScale) << "\n";
		for (const auto& edid : _config.excludedRaceEdids) {
			out << "ExcludeRace = " << edid << "\n";
		}
		F4SE::log::info("Saved AnthroCore settings to Data/F4SE/Plugins/AnthroCore/AnthroCore.ini");
		return true;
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

			F4SE::log::info(
				"Discovered custom race [{}] {} (0x{:08X}) | customHeads=({}{}) tailSlots={} archetype={}",
				rec->pluginName,
				rec->edid,
				rec->formID,
				customM ? "M" : "",
				customF ? "F" : "",
				rec->tailSlotIndices.size(),
				rec->buildProfile.archetype);

			_byFormID.emplace(rec->formID, rec.get());
			_races.push_back(std::move(rec));
		}

		// Sort alphabetically by display name (tie-breaking by plugin then EditorID) so the Race Picker is clean and predictable
		std::sort(_races.begin(), _races.end(), [](const auto& a, const auto& b) {
			const char* na = (a->race && a->race->GetFullName() && a->race->GetFullName()[0]) ? a->race->GetFullName() : a->edid.c_str();
			const char* nb = (b->race && b->race->GetFullName() && b->race->GetFullName()[0]) ? b->race->GetFullName() : b->edid.c_str();
			const std::string la = ToLower(na);
			const std::string lb = ToLower(nb);
			if (la != lb) {
				return la < lb;
			}
			const std::string pa = ToLower(a->pluginName);
			const std::string pb = ToLower(b->pluginName);
			if (pa != pb) {
				return pa < pb;
			}
			return ToLower(a->edid) < ToLower(b->edid);
		});

		F4SE::log::info("Zero-config discovery complete: {} custom playable anthro race(s)", _races.size());

		if (_config.dumpDiscoveredJson && !_races.empty()) {
			DumpDiscoveredJson();
		}

		if (_config.enableHumanKeywordPatch && !_races.empty()) {
			PatchHumanRaceKeywords();
		}

		if (_config.generateNafAafRaceDataXml && !_races.empty()) {
			GenerateNafAafRaceDataXml();
		}

		LinkRefittedHeadgearManifests();
	}

	void RaceRegistry::PatchHumanRaceKeywords()
	{
		_patchedHumanKeywords = 0;
		constexpr std::uint32_t kActorTypeHumanFormID = 0x0002CB72u;
		constexpr std::uint32_t kActorTypeNPCFormID = 0x00013794u;

		auto* kwHuman = RE::TESForm::GetFormByID<RE::BGSKeyword>(kActorTypeHumanFormID);
		auto* kwNpc = RE::TESForm::GetFormByID<RE::BGSKeyword>(kActorTypeNPCFormID);
		if (!kwHuman && !kwNpc) {
			return;
		}

		for (const auto& dr : _races) {
			if (!dr || !dr->race) {
				continue;
			}
			if (kwHuman && !dr->race->HasKeyword(kwHuman)) {
				dr->race->AddKeyword(kwHuman);
				++_patchedHumanKeywords;
				F4SE::log::info("Added missing ActorTypeHuman keyword to {} ({})", dr->edid, dr->pluginName);
			}
			if (kwNpc && !dr->race->HasKeyword(kwNpc)) {
				dr->race->AddKeyword(kwNpc);
				++_patchedHumanKeywords;
				F4SE::log::info("Added missing ActorTypeNPC keyword to {} ({})", dr->edid, dr->pluginName);
			}
		}

		if (_patchedHumanKeywords > 0) {
			F4SE::log::info("Patched {} missing ActorTypeHuman/ActorTypeNPC keyword(s) across discovered races", _patchedHumanKeywords);
		}
	}

	void RaceRegistry::GenerateNafAafRaceDataXml()
	{
		_nafXmlWritten = false;
		_aafXmlWritten = false;
		_nafAafXmlUpdatedThisBoot = false;

		namespace fs = std::filesystem;
		std::error_code ec;
		const fs::path nafDir = "Data/NAF";
		const fs::path aafDir = "Data/AAF";
		const bool hasNaf = fs::exists(nafDir, ec) && fs::is_directory(nafDir, ec);
		const bool hasAaf = fs::exists(aafDir, ec) && fs::is_directory(aafDir, ec);
		if (!hasNaf && !hasAaf) {
			return;
		}

		auto escapeXmlAttr = [](std::string_view s) {
			std::string out;
			out.reserve(s.size());
			for (char c : s) {
				switch (c) {
				case '&': out += "&amp;"; break;
				case '"': out += "&quot;"; break;
				case '<': out += "&lt;"; break;
				case '>': out += "&gt;"; break;
				default: out.push_back(c); break;
				}
			}
			return out;
		};

		std::string xml;
		xml.reserve(_races.size() * 80 + 256);
		xml += "<?xml version=\"1.0\" encoding=\"utf-8\"?>\n";
		xml += "<!-- Auto-generated by AnthroCore for all active playable custom anthro races. -->\n";
		xml += "<raceData>\n";
		xml += "    <defaults skeleton=\"Human\" graph=\"Actors\\Character\\Behaviors\\RaiderRootBehavior.hkx\" />\n";
		for (const auto& dr : _races) {
			if (!dr || !dr->race || dr->pluginName.empty()) {
				continue;
			}
			const auto* file = dr->race->GetFile(0);
			const bool isLight = file && (file->compileIndex == 0xFE);
			const std::uint32_t localForm = isLight ? (dr->formID & 0x00000FFFu) : (dr->formID & 0x00FFFFFFu);
			xml += fmt::format(
				"    <race form=\"{:08X}\" source=\"{}\" /> <!-- {} -->\n",
				localForm,
				escapeXmlAttr(dr->pluginName),
				dr->edid);
		}
		xml += "</raceData>\n";

		auto writeIfChanged = [&](const fs::path& a_dst) -> bool {
			std::string existing;
			if (fs::exists(a_dst, ec)) {
				std::ifstream in(a_dst, std::ios::binary);
				if (in) {
					existing.assign((std::istreambuf_iterator<char>(in)), std::istreambuf_iterator<char>());
				}
			}
			if (existing == xml) {
				return true;
			}
			std::ofstream out(a_dst, std::ios::binary | std::ios::trunc);
			if (!out) {
				F4SE::log::warn("Failed to write {}", a_dst.string());
				return false;
			}
			out.write(xml.data(), static_cast<std::streamsize>(xml.size()));
			_nafAafXmlUpdatedThisBoot = true;
			F4SE::log::info("Wrote {} ({} race entries)", a_dst.string(), _races.size());
			return true;
		};

		if (hasNaf) {
			_nafXmlWritten = writeIfChanged(nafDir / "AnthroCore_raceData.xml");
		}
		if (hasAaf) {
			_aafXmlWritten = writeIfChanged(aafDir / "AnthroCore_raceData.xml");
		}
	}

	void RaceRegistry::LinkRefittedHeadgearManifests()
	{
		_linkedHeadgearArmas = 0;
		_linkedHeadgearArmos = 0;
		namespace fs = std::filesystem;
		const fs::path dir = "Data/F4SE/Plugins/AnthroCore/headgear";
		std::error_code ec;
		if (!fs::exists(dir, ec) || !fs::is_directory(dir, ec)) {
			return;
		}

		auto* dh = RE::TESDataHandler::GetSingleton();
		if (!dh) {
			return;
		}

		auto lookupFormSafe = [dh](std::string_view a_modName, std::uint32_t a_localID) -> RE::TESForm* {
			const auto* file = dh->LookupModByName(a_modName);
			if (!file || file->compileIndex == 0xFF) {
				return nullptr;
			}
			const bool isLight = (file->compileIndex == 0xFE);
			const std::uint32_t masked = isLight ? (a_localID & 0x00000FFFu) : (a_localID & 0x00FFFFFFu);
			const std::uint32_t fullID = (static_cast<std::uint32_t>(file->compileIndex) << 24) |
										 (isLight ? (static_cast<std::uint32_t>(file->smallFileCompileIndex) << 12) : 0u) |
										 masked;
			return RE::TESForm::GetFormByID(fullID);
		};

		auto armaTargetsRace = [](const RE::TESObjectARMA* a_arma, const RE::TESRace* a_race) -> bool {
			if (!a_arma || !a_race) return false;
			if (a_arma->formRace == a_race) return true;
			for (const auto* r : a_arma->additionalRaces) {
				if (r == a_race) return true;
			}
			return false;
		};

		std::vector<fs::path> manifests;
		for (const auto& entry : fs::directory_iterator(dir, ec)) {
			if (entry.is_regular_file() && ToLower(entry.path().extension().string()) == ".txt") {
				manifests.push_back(entry.path());
			}
		}
		if (manifests.empty()) {
			return;
		}
		std::sort(manifests.begin(), manifests.end());

		std::size_t linkedCount = 0;
		std::size_t skippedCount = 0;
		std::unordered_set<std::uint32_t> touchedArmos;
		std::unordered_set<std::string> warnedMissingArmaPlugins;

		for (const auto& mf : manifests) {
			std::ifstream in(mf);
			std::string line;
			while (std::getline(in, line)) {
				const auto hashPos = line.find_first_of("#;");
				if (hashPos != std::string::npos) line.resize(hashPos);
				const std::string trimmed = Trim(line);
				if (trimmed.empty()) continue;

				// Format: armo_plugin|armo_local_hex|indx|arma_plugin|arma_local_hex
				std::array<std::string_view, 5> parts{};
				std::size_t start = 0;
				std::size_t partIdx = 0;
				while (partIdx < 5) {
					const auto bar = trimmed.find('|', start);
					if (bar == std::string::npos) {
						parts[partIdx++] = std::string_view(trimmed).substr(start);
						break;
					}
					parts[partIdx++] = std::string_view(trimmed).substr(start, bar - start);
					start = bar + 1;
				}
				if (partIdx != 5) {
					++skippedCount;
					continue;
				}

				std::uint32_t armoLocal = 0;
				std::uint32_t armaLocal = 0;
				std::uint16_t indx = 0;
				try {
					armoLocal = static_cast<std::uint32_t>(std::stoul(std::string(Trim(parts[1])), nullptr, 16));
					indx = static_cast<std::uint16_t>(std::stoul(std::string(Trim(parts[2])), nullptr, 10));
					armaLocal = static_cast<std::uint32_t>(std::stoul(std::string(Trim(parts[4])), nullptr, 16));
				} catch (...) {
					++skippedCount;
					continue;
				}

				const std::string armaPlugStr = Trim(parts[3]);
				if (const auto* afile = dh->LookupModByName(armaPlugStr); !afile || afile->compileIndex == 0xFF) {
					if (warnedMissingArmaPlugins.insert(ToLower(armaPlugStr)).second) {
						F4SE::log::warn(
							"Headgear manifest '{}' references '{}' which is not active in your load order — enable it in MO2/Vortex for refits to load!",
							mf.filename().string(),
							armaPlugStr);
					}
					++skippedCount;
					continue;
				}

				auto* armoForm = lookupFormSafe(Trim(parts[0]), armoLocal);
				auto* armaForm = lookupFormSafe(armaPlugStr, armaLocal);
				auto* armo = armoForm ? armoForm->As<RE::TESObjectARMO>() : nullptr;
				auto* arma = armaForm ? armaForm->As<RE::TESObjectARMA>() : nullptr;
				if (!armo || !arma || !arma->formRace) {
					++skippedCount;
					continue;
				}

				// Honor AuthorOptOut / ExcludeRace even on pre-built headgear manifests
				const std::string rEdid = arma->formRace->formEditorID.c_str() ? arma->formRace->formEditorID.c_str() : "";
				std::string rPlug;
				if (const auto* rf = arma->formRace->GetFile(0); rf && rf->filename[0]) {
					rPlug = rf->filename;
				}
				if (AuthorOptOut::IsOptedOut(rPlug, rEdid) || _config.excludedRaceEdids.contains(ToLower(rEdid))) {
					++skippedCount;
					continue;
				}

				const std::uint32_t newSlots = arma->BGSBipedObjectForm::GetFilledSlots();
				bool alreadyLinked = false;
				bool foundHumanPrio = false;
				std::uint8_t minHumanPrio[2] = { 255u, 255u };
				std::uint16_t resolvedIndex = indx;

				// Collect all races targeted by this injected ARMA (primary + additionalRaces)
				std::vector<const RE::TESRace*> targetRaces;
				targetRaces.push_back(arma->formRace);
				for (const auto* ar : arma->additionalRaces) {
					if (ar) targetRaces.push_back(ar);
				}
				std::vector<bool> raceCovered(targetRaces.size(), false);

				// Track the first HumanRace-targeting ARMA in modelArray that shares headgear slots
				// (fallback to first HumanRace ARMA overall if none overlapped).
				// Fallout 4's engine iterates ARMO::modelArray top-to-bottom and returns the first
				// matching ARMA; for races using HumanRace as armorParentRace, custom-race ARMAs
				// MUST sit above the HumanRace ARMA (while staying below any pre-existing hand-crafted
				// custom-race ARMAs already at the top of modelArray).
				std::uint32_t insertIdx = armo->modelArray.size();
				std::uint32_t firstAnyHumanIdx = armo->modelArray.size();

				for (std::uint32_t idx = 0; idx < armo->modelArray.size(); ++idx) {
					const auto* ea = armo->modelArray[idx].armorAddon;
					if (!ea) continue;
					if (ea == arma) {
						alreadyLinked = true;
						break;
					}
					const bool targetsHuman = armaTargetsRace(ea, _humanRace);
					if (targetsHuman && firstAnyHumanIdx == armo->modelArray.size()) {
						firstAnyHumanIdx = idx;
					}

					const std::uint32_t eaSlots = ea->BGSBipedObjectForm::GetFilledSlots();
					if ((eaSlots & newSlots) == 0) continue;

					if (targetsHuman) {
						if (insertIdx == armo->modelArray.size()) {
							insertIdx = idx;
							resolvedIndex = armo->modelArray[idx].index;
						}
						foundHumanPrio = true;
						minHumanPrio[0] = std::min(minHumanPrio[0], static_cast<std::uint8_t>(ea->data.priorities[0]));
						minHumanPrio[1] = std::min(minHumanPrio[1], static_cast<std::uint8_t>(ea->data.priorities[1]));
					} else {
						for (std::size_t ri = 0; ri < targetRaces.size(); ++ri) {
							if (!raceCovered[ri] && armaTargetsRace(ea, targetRaces[ri])) {
								raceCovered[ri] = true;
							}
						}
					}
				}
				if (insertIdx == armo->modelArray.size()) {
					insertIdx = firstAnyHumanIdx;
				}

				const bool allRacesAlreadyCovered = std::all_of(
					raceCovered.begin(), raceCovered.end(), [](bool c) { return c; });
				if (alreadyLinked || allRacesAlreadyCovered) {
					++skippedCount;
					continue;
				}

				// In Fallout 4, LOWER ARMA DNAM priority wins slot ties (0 beats 1).
				// Clamp injected ARMA priority <= HumanRace's priority (0 on vanilla headgear) so
				// HumanRace never overrides our top-of-list custom ARMA — even for existing ESPs
				// built with priority 1.
				const std::uint8_t targetPrio[2] = {
					foundHumanPrio ? minHumanPrio[0] : static_cast<std::uint8_t>(0u),
					foundHumanPrio ? minHumanPrio[1] : static_cast<std::uint8_t>(0u),
				};
				for (int s = 0; s < 2; ++s) {
					if (static_cast<std::uint8_t>(arma->data.priorities[s]) > targetPrio[s]) {
						arma->data.priorities[s] = static_cast<std::int8_t>(targetPrio[s]);
					}
				}

				RE::TESObjectARMO::ArmorAddon entry{};
				entry.index = resolvedIndex;
				entry.armorAddon = arma;
				armo->modelArray.push_back(entry);
				if (insertIdx + 1 < armo->modelArray.size()) {
					for (std::uint32_t j = armo->modelArray.size() - 1; j > insertIdx; --j) {
						armo->modelArray[j] = armo->modelArray[j - 1];
					}
					armo->modelArray[insertIdx] = entry;
				}

				++linkedCount;
				touchedArmos.insert(armo->GetFormID());
			}
		}

		_linkedHeadgearArmas = linkedCount;
		_linkedHeadgearArmos = touchedArmos.size();
		F4SE::log::info(
			"Linked {} refitted headgear ARMA(s) across {} ARMO(s) from {} manifest(s) (skipped {})",
			linkedCount, touchedArmos.size(), manifests.size(), skippedCount);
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
			out << "  {\n";
			out << "    \"edid\": \"" << EscapeJson(r.edid) << "\",\n";
			out << "    \"plugin\": \"" << EscapeJson(r.pluginName) << "\",\n";
			out << "    \"form_id\": \"" << fmt::format("0x{:08X}", r.formID) << "\",\n";
			out << "    \"head_nif_female\": \"" << EscapeJson(r.headNifFemale) << "\",\n";
			out << "    \"eyes_nif_female\": \"" << EscapeJson(r.eyesNifFemale) << "\",\n";
			out << "    \"head_nif_male\": \"" << EscapeJson(r.headNifMale) << "\",\n";
			out << "    \"eyes_nif_male\": \"" << EscapeJson(r.eyesNifMale) << "\",\n";
			out << "    \"archetype\": \"" << EscapeJson(r.buildProfile.archetype) << "\",\n";
			out << "    \"height_scale\": " << r.buildProfile.heightScale << ",\n";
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
