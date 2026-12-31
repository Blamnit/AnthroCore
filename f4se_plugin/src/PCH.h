#pragma once

#include <algorithm>
#include <array>
#include <atomic>
#include <cctype>
#include <cmath>
#include <cstdint>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <functional>
#include <memory>
#include <mutex>
#include <optional>
#include <string>
#include <string_view>
#include <unordered_map>
#include <unordered_set>
#include <variant>
#include <vector>

#include <spdlog/sinks/basic_file_sink.h>
#include <spdlog/spdlog.h>

#include "F4SE/F4SE.h"
#include "RE/Bethesda/Actor.h"
#include "RE/Bethesda/BGSHeadPart.h"
#include "RE/Bethesda/BGSPrimitive.h"
#include "RE/Bethesda/BGSStoryManagerTreeForm.h"
#include "RE/Bethesda/BSExtraData.h"
#include "RE/Bethesda/BSPointerHandle.h"
#include "RE/Bethesda/BSResourceNiBinaryStream.h"
#include "RE/Bethesda/BSScript/IVirtualMachine.h"
#include "RE/Bethesda/BSScriptUtil.h"
#include "RE/Bethesda/Events.h"
#include "RE/Bethesda/FormUtil.h"
#include "RE/Bethesda/IMenu.h"
#include "RE/Bethesda/Main.h"
#include "RE/Bethesda/MessageMenuManager.h"
#include "RE/Bethesda/PlayerCharacter.h"
#include "RE/Bethesda/PowerArmor.h"
#include "RE/Bethesda/ProcessLists.h"
#include "RE/Bethesda/TESBoundAnimObjects.h"
#include "RE/Bethesda/TESBoundObjects.h"
#include "RE/Bethesda/TESObjectREFRs.h"
#include "RE/Bethesda/TESDataHandler.h"
#include "RE/Bethesda/TESRace.h"
#include "RE/Bethesda/UI.h"
#include "RE/Bethesda/UIMessageQueue.h"
#include "RE/NetImmerse/NiAVObject.h"
#include "RE/NetImmerse/NiMatrix3.h"
#include "RE/NetImmerse/NiNode.h"
#include "RE/NetImmerse/NiPoint3.h"
#include "RE/NetImmerse/NiTransform.h"
#include "RE/NetImmerse/NiUpdateData.h"

using namespace std::literals;
