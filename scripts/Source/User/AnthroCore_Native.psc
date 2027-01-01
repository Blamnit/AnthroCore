Scriptname AnthroCore_Native Hidden Native

; Runtime status & zero-config race discovery
Bool Function IsLoaded() Global Native
Int Function GetDiscoveredRaceCount() Global Native
Bool Function IsAnthroActor(Actor akActor) Global Native

; Slot-agnostic tail lifecycle
Int Function GetPrimaryTailSlot(Actor akActor) Global Native
Function SetTailHidden(Actor akActor, Bool abHidden) Global Native

; Opt-in per-race build profile queries (parked / disabled by default)
Bool Function IsRaceBodyOffsetsEnabled() Global Native
String Function GetRaceArchetype(Actor akActor) Global Native
Float Function GetRaceHeightScale(Actor akActor) Global Native
String[] Function GetRaceMorphNames(Actor akActor, Bool abIsFemale) Global Native
Float[] Function GetRaceMorphValues(Actor akActor, Bool abIsFemale) Global Native

; Species picker & F4SE cosave persistence controls
Function OpenSpeciesPicker() Global Native
Function ClearSavedSpecies() Global Native
