"""Pure EN / ID / Bilingual lookup for MEP calculation reports.

Ported verbatim from packages/mechx_engine/lib/report/report_strings.dart
and power_oneline_text.dart, extended with Bilingual ("ID / EN") formatting
and dedicated // VERIFY & IssueAck register strings.
"""
from __future__ import annotations

from collections.abc import Mapping
import re
from typing import Any

from ..document.schema import DrawingLanguage
from ..network.network import NodeComponent
from ..sizing._types import DartStrEnum, export_camel_aliases
from ..sizing.bom import FittingType
from ..sizing.fire_sprinkler import FireHazardClass


class ReportLocale(DartStrEnum):
    """Languages supported by the calculation report renderer."""

    en = "en"
    id = "id"
    bilingual = "bilingual"

    @staticmethod
    def parse(raw: Any) -> ReportLocale:
        if isinstance(raw, ReportLocale):
            return raw
        if isinstance(raw, DrawingLanguage):
            if raw == DrawingLanguage.english:
                return ReportLocale.en
            if raw == DrawingLanguage.indonesian:
                return ReportLocale.id
            return ReportLocale.bilingual
        s = str(raw or "").strip().lower()
        if s in ("en", "eng", "english"):
            return ReportLocale.en
        if s in ("id", "ind", "indonesian", "bahasa"):
            return ReportLocale.id
        if s in ("bilingual", "bi", "id_en", "id/en"):
            return ReportLocale.bilingual
        return ReportLocale.en


class RptStringKey(DartStrEnum):
    """Symbolic keys for every localizable report-body string."""

    headingDesignBasis = 'headingDesignBasis'
    headingRevisionHistory = 'headingRevisionHistory'
    tblDate = 'tblDate'
    tblDescription = 'tblDescription'
    tblService = 'tblService'
    tblType = 'tblType'
    tblSize = 'tblSize'
    verdictOk = 'verdictOk'
    verdictOver = 'verdictOver'
    calcTitle = 'calcTitle'
    calcGenerated = 'calcGenerated'
    calcStandardsBasis = 'calcStandardsBasis'
    headingUnverified = 'headingUnverified'
    headingBuilding = 'headingBuilding'
    headingWaterSupply = 'headingWaterSupply'
    headingPressureZones = 'headingPressureZones'
    headingFireProtection = 'headingFireProtection'
    headingHvac = 'headingHvac'
    headingStorm = 'headingStorm'
    headingBom = 'headingBom'
    headingFittings = 'headingFittings'
    dbLevels = 'dbLevels'
    dbLevelsValue = 'dbLevelsValue'
    dbOccupancy = 'dbOccupancy'
    dbOccupancyValue = 'dbOccupancyValue'
    dbFeedStrategy = 'dbFeedStrategy'
    dbTargetResidual = 'dbTargetResidual'
    dbDesignRainfall = 'dbDesignRainfall'
    dbDesignRainfallValue = 'dbDesignRainfallValue'
    dbFireProtection = 'dbFireProtection'
    dbFireNoneModelled = 'dbFireNoneModelled'
    dbFireSprinkler = 'dbFireSprinkler'
    dbFireStandpipe = 'dbFireStandpipe'
    occPrivate = 'occPrivate'
    occPublic = 'occPublic'
    occAssembly = 'occAssembly'
    statusSecondary = 'statusSecondary'
    statusNotSni = 'statusNotSni'
    unverifiedAllVerified = 'unverifiedAllVerified'
    unverifiedIntro = 'unverifiedIntro'
    tblFloor = 'tblFloor'
    tblHeightM = 'tblHeightM'
    tblElevationM = 'tblElevationM'
    buildingTotalHeight = 'buildingTotalHeight'
    wsFeedStrategy = 'wsFeedStrategy'
    wsTargetResidual = 'wsTargetResidual'
    wsPumpHead = 'wsPumpHead'
    wsPumpMotor = 'wsPumpMotor'
    wsPumpTagged = 'wsPumpTagged'
    wsOperatingPoint = 'wsOperatingPoint'
    wsMatchStable = 'wsMatchStable'
    wsMatchUnstable = 'wsMatchUnstable'
    wsSystemCurve = 'wsSystemCurve'
    wsNpsh = 'wsNpsh'
    wsCavRisk = 'wsCavRisk'
    wsCavAdequate = 'wsCavAdequate'
    wsDownfeed = 'wsDownfeed'
    wsDownfeedGravity = 'wsDownfeedGravity'
    wsDownfeedBooster = 'wsDownfeedBooster'
    wsHotWaterRecirc = 'wsHotWaterRecirc'
    wsWaterHeater = 'wsWaterHeater'
    wsTankFill = 'wsTankFill'
    wsTankFillUnset = 'wsTankFillUnset'
    wsTankKindGround = 'wsTankKindGround'
    wsTankKindRoof = 'wsTankKindRoof'
    wsMainsPressure = 'wsMainsPressure'
    wsMainsShort = 'wsMainsShort'
    wsDailyDemand = 'wsDailyDemand'
    wsDailyDemandBasis = 'wsDailyDemandBasis'
    wsReserveTank = 'wsReserveTank'
    wsReserveFireShare = 'wsReserveFireShare'
    wsReserveTotal = 'wsReserveTotal'
    wsReserveDays = 'wsReserveDays'
    wsReserveDaysHours = 'wsReserveDaysHours'
    wsReserveNoDemand = 'wsReserveNoDemand'
    wsReserveExcluded = 'wsReserveExcluded'
    wsLegionella = 'wsLegionella'
    tblZoneFloors = 'tblZoneFloors'
    tblTopResidual = 'tblTopResidual'
    tblBottomStatic = 'tblBottomStatic'
    tblWithinLimit = 'tblWithinLimit'
    fireSprinklerKey = 'fireSprinklerKey'
    fireSprinklerValue = 'fireSprinklerValue'
    fireRemoteAreaKey = 'fireRemoteAreaKey'
    fireRemoteAreaValue = 'fireRemoteAreaValue'
    fireRemoteAreaVerdictOk = 'fireRemoteAreaVerdictOk'
    fireRemoteAreaVerdictUnder = 'fireRemoteAreaVerdictUnder'
    fireRemoteAreaVerdictGoverned = 'fireRemoteAreaVerdictGoverned'
    fireStandpipeKey = 'fireStandpipeKey'
    fireStandpipeValue = 'fireStandpipeValue'
    firePumpKey = 'firePumpKey'
    firePumpDuty = 'firePumpDuty'
    firePumpStandby = 'firePumpStandby'
    firePumpValue = 'firePumpValue'
    firePumpVerdictOversized = 'firePumpVerdictOversized'
    firePumpVerdictWithin = 'firePumpVerdictWithin'
    fireOverPressureKey = 'fireOverPressureKey'
    fireOverPressureSystemKey = 'fireOverPressureSystemKey'
    fireOverPressureValue = 'fireOverPressureValue'
    fireStandpipeOverPressureValue = 'fireStandpipeOverPressureValue'
    fireOverPressureShare = 'fireOverPressureShare'
    fireOutletStaticKey = 'fireOutletStaticKey'
    fireOutletStaticValue = 'fireOutletStaticValue'
    firePressureClassKey = 'firePressureClassKey'
    firePressureClassValue = 'firePressureClassValue'
    fireTankReserveKey = 'fireTankReserveKey'
    fireTankReserveValue = 'fireTankReserveValue'
    fireTankReserveUnset = 'fireTankReserveUnset'
    fireTankReserveOk = 'fireTankReserveOk'
    fireTankReserveShort = 'fireTankReserveShort'
    fireZoneKey = 'fireZoneKey'
    fireZoneValue = 'fireZoneValue'
    fireZoneRelayKey = 'fireZoneRelayKey'
    fireZoneRelayValue = 'fireZoneRelayValue'
    fireZoneGovernsOwn = 'fireZoneGovernsOwn'
    fireZoneGovernsFill = 'fireZoneGovernsFill'
    fireZoneBreakTankKey = 'fireZoneBreakTankKey'
    fireZoneBreakTankValue = 'fireZoneBreakTankValue'
    fireZoneFillPipe = 'fireZoneFillPipe'
    fireHoseStationResidualKey = 'fireHoseStationResidualKey'
    fireHoseStationResidualValue = 'fireHoseStationResidualValue'
    fireJockeyKey = 'fireJockeyKey'
    fireZoneJockeyKey = 'fireZoneJockeyKey'
    esFireZoneService = 'esFireZoneService'
    fireJockeyValue = 'fireJockeyValue'
    fireJockeyStandby = 'fireJockeyStandby'
    hvacTrunkAirflow = 'hvacTrunkAirflow'
    hvacFanStatic = 'hvacFanStatic'
    hvacFanMotor = 'hvacFanMotor'
    hvacExhaustAirflow = 'hvacExhaustAirflow'
    hvacExhaustStatic = 'hvacExhaustStatic'
    hvacExhaustMotor = 'hvacExhaustMotor'
    hvacFanUnitValue = 'hvacFanUnitValue'
    hvacOperatingPoint = 'hvacOperatingPoint'
    hvacOperatingPointValue = 'hvacOperatingPointValue'
    hvacAirBalance = 'hvacAirBalance'
    hvacAirBalanceValue = 'hvacAirBalanceValue'
    stormRainfall = 'stormRainfall'
    stormRunoffC = 'stormRunoffC'
    stormRunoffCValue = 'stormRunoffCValue'
    tblLengthM = 'tblLengthM'
    tblSegments = 'tblSegments'
    tblMaterial = 'tblMaterial'
    bomRiser = 'bomRiser'
    bomRun = 'bomRun'
    tblFitting = 'tblFitting'
    tblCount = 'tblCount'
    calcClosingNote = 'calcClosingNote'
    headingRunSchedule = 'headingRunSchedule'
    tblFixtureUnits = 'tblFixtureUnits'
    tblFlowLps = 'tblFlowLps'
    tblVelocityMs = 'tblVelocityMs'
    runScheduleStackRaised = 'runScheduleStackRaised'
    svcColdWater = 'svcColdWater'
    svcHotWater = 'svcHotWater'
    svcDrainage = 'svcDrainage'
    svcVent = 'svcVent'
    svcRainwater = 'svcRainwater'
    svcSupplyAir = 'svcSupplyAir'
    svcReturnAir = 'svcReturnAir'
    svcExhaust = 'svcExhaust'
    svcSprinkler = 'svcSprinkler'
    svcHydrant = 'svcHydrant'
    elecTitle = 'elecTitle'
    elecDate = 'elecDate'
    elecStandard = 'elecStandard'
    edbSupply = 'edbSupply'
    edbConnectedLoad = 'edbConnectedLoad'
    edbConnectedLoadValue = 'edbConnectedLoadValue'
    edbConnectedInclUps = 'edbConnectedInclUps'
    edbEarthingSystem = 'edbEarthingSystem'
    edbOriginFault = 'edbOriginFault'
    edbOriginFaultValue = 'edbOriginFaultValue'
    edbClearingTime = 'edbClearingTime'
    edbClearingTimeKey = 'edbClearingTimeKey'
    edbServiceSectionKey = 'edbServiceSectionKey'
    edbServiceSectionValue = 'edbServiceSectionValue'
    edbClearingTimeValue = 'edbClearingTimeValue'
    edbFaultBasisExplicit = 'edbFaultBasisExplicit'
    edbFaultBasisEstimate = 'edbFaultBasisEstimate'
    edbFaultBasisDefault = 'edbFaultBasisDefault'
    edbFaultBasisSupplyStudy = 'edbFaultBasisSupplyStudy'
    edbFaultBasisGenerator = 'edbFaultBasisGenerator'
    edbFaultBasisInverter = 'edbFaultBasisInverter'
    headingSupplySummary = 'headingSupplySummary'
    ssSystem = 'ssSystem'
    ssDiversifiedDemand = 'ssDiversifiedDemand'
    ssOriginDemand = 'ssOriginDemand'
    ssMvProtection = 'ssMvProtection'
    headingPanels = 'headingPanels'
    panelIncomer = 'panelIncomer'
    panelMainBusbar = 'panelMainBusbar'
    busbarReasonWithstand = 'busbarReasonWithstand'
    busbarReasonContinuous = 'busbarReasonContinuous'
    panelWithstand = 'panelWithstand'
    panelBusbarSections = 'panelBusbarSections'
    panelNeutralBar = 'panelNeutralBar'
    panelNeutralOversize = 'panelNeutralOversize'
    panelDemand = 'panelDemand'
    panelDemandCurrentSplit = 'panelDemandCurrentSplit'
    panelPhaseBalance = 'panelPhaseBalance'
    tblWay = 'tblWay'
    tblIb = 'tblIb'
    tblPhase = 'tblPhase'
    tblBreaker = 'tblBreaker'
    tblCable = 'tblCable'
    tblLength = 'tblLength'
    tblVdropCum = 'tblVdropCum'
    tblRcd = 'tblRcd'
    headingEarthing = 'headingEarthing'
    eMainEarthing = 'eMainEarthing'
    eMainBonding = 'eMainBonding'
    eElectrodeTarget = 'eElectrodeTarget'
    headingPowerOneLine = 'headingPowerOneLine'
    headingSourceInterlocks = 'headingSourceInterlocks'
    headingWarnings = 'headingWarnings'
    headingUnverifiedElec = 'headingUnverifiedElec'
    unverifiedElecIntro = 'unverifiedElecIntro'
    mepTitle = 'mepTitle'
    mepGenerated = 'mepGenerated'
    mepUnifiedIntro = 'mepUnifiedIntro'
    mepMechStandard = 'mepMechStandard'
    mepElecStandard = 'mepElecStandard'
    mepHeadingMechPlumb3 = 'mepHeadingMechPlumb3'
    mepHeadingElectrical = 'mepHeadingElectrical'
    mepHeadingMechPlumb1 = 'mepHeadingMechPlumb1'
    headingComplianceSummary = 'headingComplianceSummary'
    complianceReviewed = 'complianceReviewed'
    compliancePass = 'compliancePass'
    complianceReviewRequired = 'complianceReviewRequired'
    complianceItemReview = 'complianceItemReview'
    tblCheck = 'tblCheck'
    tblVerdict = 'tblVerdict'
    tblDetail = 'tblDetail'
    headingEquipmentSchedule = 'headingEquipmentSchedule'
    esProjectDate = 'esProjectDate'
    esNoEquipment = 'esNoEquipment'
    catPumps = 'catPumps'
    catFans = 'catFans'
    catAirHandling = 'catAirHandling'
    catPanels = 'catPanels'
    catTransformer = 'catTransformer'
    catGenerator = 'catGenerator'
    catCapacitorBank = 'catCapacitorBank'
    catDistributedSource = 'catDistributedSource'
    catTanks = 'catTanks'
    catWaterHeaters = 'catWaterHeaters'
    esWaterHeaterService = 'esWaterHeaterService'
    esWaterHeaterDuty = 'esWaterHeaterDuty'
    esWaterHeaterSize = 'esWaterHeaterSize'
    tblTag = 'tblTag'
    tblDuty = 'tblDuty'
    tblModelSpec = 'tblModelSpec'
    tblQty = 'tblQty'
    esClosingNote = 'esClosingNote'
    sysThreePhase = 'sysThreePhase'
    sysSinglePhase = 'sysSinglePhase'
    esPanelService = 'esPanelService'
    esPanelDuty = 'esPanelDuty'
    esPanelSize = 'esPanelSize'
    esMotorSize = 'esMotorSize'
    esRoomEstimateNoDucts = 'esRoomEstimateNoDucts'
    esRoomEstimateRoomOnly = 'esRoomEstimateRoomOnly'
    esAcDuty = 'esAcDuty'
    esAcSize = 'esAcSize'
    esTransformerService = 'esTransformerService'
    esGeneratorService = 'esGeneratorService'
    esGeneratorPrimeService = 'esGeneratorPrimeService'
    esCapBankService = 'esCapBankService'
    esBatteryService = 'esBatteryService'
    esPvService = 'esPvService'
    esInverterService = 'esInverterService'
    esCapBankRecommendedService = 'esCapBankRecommendedService'
    esCapBankApfcDuty = 'esCapBankApfcDuty'
    esCapBankDetuned = 'esCapBankDetuned'
    esAcCassette = 'esAcCassette'
    esAcSplitWall = 'esAcSplitWall'
    esAcDucted = 'esAcDucted'
    esRoofTankService = 'esRoofTankService'
    esGroundTankService = 'esGroundTankService'
    esFireBreakTankService = 'esFireBreakTankService'
    esTankCapacityUnset = 'esTankCapacityUnset'
    esTankCapacityUnsetNote = 'esTankCapacityUnsetNote'
    esTankCapacityAutoNote = 'esTankCapacityAutoNote'
    earthNoteTnCs = 'earthNoteTnCs'
    earthNoteTnS = 'earthNoteTnS'
    earthNoteTt = 'earthNoteTt'
    earthTailRcd = 'earthTailRcd'
    earthTailOcpd = 'earthTailOcpd'
    stormRainfallValue = 'stormRainfallValue'
    pdfPreparedBy = 'pdfPreparedBy'
    pdfCheckedBy = 'pdfCheckedBy'
    pdfApprovedBy = 'pdfApprovedBy'
    pdfPageOf = 'pdfPageOf'
    docCalcReport = 'docCalcReport'
    docMepReport = 'docMepReport'
    docEquipSchedule = 'docEquipSchedule'
    headingDrawings = 'headingDrawings'
    capMechRiser = 'capMechRiser'
    capElecSld = 'capElecSld'
    untitledProject = 'untitledProject'
    feedUpfeed = 'feedUpfeed'
    feedDownfeed = 'feedDownfeed'
    feedBoosterNoTank = 'feedBoosterNoTank'
    feedDirectMains = 'feedDirectMains'
    esSvcDomesticWater = 'esSvcDomesticWater'
    esSvcFireStandpipe = 'esSvcFireStandpipe'
    esSvcMechVent = 'esSvcMechVent'
    esSvcExhaustVent = 'esSvcExhaustVent'
    esSvcTransferPump = 'esSvcTransferPump'
    esSvcSewageEjector = 'esSvcSewageEjector'
    esSvcSewageEjectorStandby = 'esSvcSewageEjectorStandby'
    esSvcHwRecirc = 'esSvcHwRecirc'
    esSvcDomesticWaterStandby = 'esSvcDomesticWaterStandby'
    esSvcTransferPumpStandby = 'esSvcTransferPumpStandby'
    esSvcHwRecircStandby = 'esSvcHwRecircStandby'
    warnLeadIn = 'warnLeadIn'
    lkGeneral = 'lkGeneral'
    lkLighting = 'lkLighting'
    lkSocket = 'lkSocket'
    lkHeating = 'lkHeating'
    lkHvac = 'lkHvac'
    lkMotor = 'lkMotor'
    lkPump = 'lkPump'
    lkEvCharger = 'lkEvCharger'
    lkWelding = 'lkWelding'
    lkCapacitor = 'lkCapacitor'
    lkUps = 'lkUps'
    lkSpare = 'lkSpare'
    lkFeeder = 'lkFeeder'
    pnUtility = 'pnUtility'
    pnGenerator = 'pnGenerator'
    pnAts = 'pnAts'
    pnCos = 'pnCos'
    olMainLvBus = 'olMainLvBus'
    olMainPanel = 'olMainPanel'
    olPlnUtility = 'olPlnUtility'
    olGenerator = 'olGenerator'
    olEssentialBus = 'olEssentialBus'
    olHybridInverter = 'olHybridInverter'
    olSolarArray = 'olSolarArray'
    olBattery = 'olBattery'
    olPvInverter = 'olPvInverter'
    olBatteryInverter = 'olBatteryInverter'
    olUpsCriticalBus = 'olUpsCriticalBus'
    olManualChangeover = 'olManualChangeover'
    olTransferSwitch = 'olTransferSwitch'
    olVoltsLv = 'olVoltsLv'
    olNoteLead = 'olNoteLead'
    esSvcFireSprinkler = 'esSvcFireSprinkler'
    esSvcFireStandbyPump = 'esSvcFireStandbyPump'
    esSvcFireJockeyPump = 'esSvcFireJockeyPump'
    esSvcFireTransferPump = 'esSvcFireTransferPump'
    dbDrainageSlope = 'dbDrainageSlope'
    dbDrainageSlopeValue = 'dbDrainageSlopeValue'
    pnPv = 'pnPv'
    pnPvInverter = 'pnPvInverter'
    pnBattery = 'pnBattery'
    pnBatteryInverter = 'pnBatteryInverter'
    pnHybridInverter = 'pnHybridInverter'
    pnBus = 'pnBus'
    pnMainPanel = 'pnMainPanel'
    pnTransformer = 'pnTransformer'
    pnCapacitor = 'pnCapacitor'
    ilMechanical = 'ilMechanical'
    ilElectrical = 'ilElectrical'
    hazLight = 'hazLight'
    hazOh1 = 'hazOh1'
    hazOh2 = 'hazOh2'
    hazExtra = 'hazExtra'
    fitElbow = 'fitElbow'
    fitTee = 'fitTee'
    fitCross = 'fitCross'
    fitReducer = 'fitReducer'
    mqTitle = 'mqTitle'
    mqMechBom = 'mqMechBom'
    mqElecBom = 'mqElecBom'
    mqMechHead = 'mqMechHead'
    mqElecHead = 'mqElecHead'
    mqUnpriced = 'mqUnpriced'
    mqQuotation = 'mqQuotation'
    mqQuoteHead = 'mqQuoteHead'
    mqMechMaterial = 'mqMechMaterial'
    mqElecMaterial = 'mqElecMaterial'
    mqMaterialSubtotal = 'mqMaterialSubtotal'
    mqLabour = 'mqLabour'
    mqOverhead = 'mqOverhead'
    mqContingency = 'mqContingency'
    mqMargin = 'mqMargin'
    mqGrandTotal = 'mqGrandTotal'
    mqUnmeasuredNote = 'mqUnmeasuredNote'
    mqUnpricedNote = 'mqUnpricedNote'
    mqAssumedNote = 'mqAssumedNote'
    mqEquipmentNote = 'mqEquipmentNote'
    sevError = 'sevError'
    sevWarn = 'sevWarn'
    sevInfo = 'sevInfo'
    phaseCell3ph = 'phaseCell3ph'
    olGenStandby = 'olGenStandby'
    olGenSizing = 'olGenSizing'
    olGenStepLoad = 'olGenStepLoad'
    olGenStepLoadOk = 'olGenStepLoadOk'
    olGenStepLoadStaged = 'olGenStepLoadStaged'
    olGenSizingRunning = 'olGenSizingRunning'
    olGenSizingMotorStart = 'olGenSizingMotorStart'
    olGenSizingDisconnection = 'olGenSizingDisconnection'
    olGenPrime = 'olGenPrime'
    fireSystemPumpKey = 'fireSystemPumpKey'
    fireSystemSprinkler = 'fireSystemSprinkler'
    fireSystemStandpipe = 'fireSystemStandpipe'
    fireSystemTransfer = 'fireSystemTransfer'
    fireGravityKey = 'fireGravityKey'
    fireGravityValue = 'fireGravityValue'
    fireGravityOk = 'fireGravityOk'
    fireGravityShort = 'fireGravityShort'
    fireDryKey = 'fireDryKey'
    fireDryValue = 'fireDryValue'
    headingDocumentControl = 'headingDocumentControl'
    dcProjectAddress = 'dcProjectAddress'
    dcOwner = 'dcOwner'
    dcClient = 'dcClient'
    dcConsultant = 'dcConsultant'
    dcDocNumber = 'dcDocNumber'
    dcRevisionTag = 'dcRevisionTag'
    dcIssueStatus = 'dcIssueStatus'
    dcPreparedBy = 'dcPreparedBy'
    dcCheckedBy = 'dcCheckedBy'
    dcApprovedBy = 'dcApprovedBy'
    headingRoomAirCooling = 'headingRoomAirCooling'
    tblRoom = 'tblRoom'
    tblAreaM2 = 'tblAreaM2'
    tblAch = 'tblAch'
    tblAirflowLps = 'tblAirflowLps'
    tblCoolingKw = 'tblCoolingKw'
    tblCoolingPk = 'tblCoolingPk'
    tblEquipmentDuty = 'tblEquipmentDuty'
    headingDrainageVentStorm = 'headingDrainageVentStorm'
    headingUnverifiedStandards = 'headingUnverifiedStandards'
    unverifiedStandardsIntro = 'unverifiedStandardsIntro'
    tblDiscipline = 'tblDiscipline'
    tblCitation = 'tblCitation'
    tblStatus = 'tblStatus'
    tblVerifyNote = 'tblVerifyNote'
    headingDesignIssuesAck = 'headingDesignIssuesAck'
    issuesNone = 'issuesNone'
    tblSeverity = 'tblSeverity'
    tblIssueCode = 'tblIssueCode'
    tblElement = 'tblElement'
    tblAckStatus = 'tblAckStatus'
    tblAuthorDate = 'tblAuthorDate'
    tblAckNote = 'tblAckNote'
    ackStatusAcknowledged = 'ackStatusAcknowledged'
    ackStatusOpen = 'ackStatusOpen'


k_report_strings_en: dict[RptStringKey, str] = {
    RptStringKey.headingDesignBasis: 'Design basis',
    RptStringKey.headingRevisionHistory: 'Revision history',
    RptStringKey.tblDate: 'Date',
    RptStringKey.tblDescription: 'Description',
    RptStringKey.tblService: 'Service',
    RptStringKey.tblType: 'Type',
    RptStringKey.tblSize: 'Size',
    RptStringKey.verdictOk: 'OK',
    RptStringKey.verdictOver: 'OVER',
    RptStringKey.calcTitle: 'MEP Calculation Report — {name}',
    RptStringKey.calcGenerated: '_Generated {date} · iSystem_',
    RptStringKey.calcStandardsBasis: '**Standards basis:** {name}. Designed to SNI 8153:2015; the 2025 edition has been published — differences under review.',
    RptStringKey.headingUnverified: 'Unverified values',
    RptStringKey.headingBuilding: 'Building',
    RptStringKey.headingWaterSupply: 'Water supply',
    RptStringKey.headingPressureZones: 'Pressure zones (PRV)',
    RptStringKey.headingFireProtection: 'Fire protection',
    RptStringKey.headingHvac: 'HVAC (air)',
    RptStringKey.headingStorm: 'Storm / rainwater',
    RptStringKey.headingBom: 'Bill of materials',
    RptStringKey.headingFittings: 'Fittings (estimated)',
    RptStringKey.dbLevels: 'Levels:',
    RptStringKey.dbLevelsValue: '**{count}**, total height **{height} m**',
    RptStringKey.dbOccupancy: 'Occupancy class:',
    RptStringKey.dbOccupancyValue: '**{label}** (UBAP fixture-unit loads / Hunter demand)',
    RptStringKey.dbFeedStrategy: 'Water feed strategy:',
    RptStringKey.dbTargetResidual: 'Target fixture residual:',
    RptStringKey.dbDesignRainfall: 'Design rainfall:',
    RptStringKey.dbDesignRainfallValue: '**{mm} mm/hr** · runoff C **{c}** (rational method)',
    RptStringKey.dbFireProtection: 'Fire protection:',
    RptStringKey.dbFireNoneModelled: 'none modelled',
    RptStringKey.dbFireSprinkler: 'sprinkler',
    RptStringKey.dbFireStandpipe: 'standpipe / hydrant',
    RptStringKey.occPrivate: 'Private',
    RptStringKey.occPublic: 'Public',
    RptStringKey.occAssembly: 'Assembly',
    RptStringKey.statusSecondary: ' _(secondary source — confirm against the SNI clause)_',
    RptStringKey.statusNotSni: ' _(not an SNI clause — general engineering practice)_',
    RptStringKey.unverifiedAllVerified: 'All standard values used are verified against source text.',
    RptStringKey.unverifiedIntro: 'The following values are placeholders / secondary-sourced and MUST be confirmed against the official standard before this report is used for a submission:',
    RptStringKey.tblFloor: 'Floor',
    RptStringKey.tblHeightM: 'Height (m)',
    RptStringKey.tblElevationM: 'Elevation (m)',
    RptStringKey.buildingTotalHeight: 'Total height: **{height} m** over {levels} levels.',
    RptStringKey.wsFeedStrategy: '- Feed strategy: **{strategy}**',
    RptStringKey.wsTargetResidual: '- Target fixture residual: **{kpa} kPa**',
    RptStringKey.wsPumpHead: '- Pump head: **{m} m**',
    RptStringKey.wsPumpMotor: '- Pump motor: **{kw} kW**',
    RptStringKey.wsPumpTagged: '- Pump {tag} ({service}): **{lps} L/s @ {m} m**, motor **{kw} kW**',
    RptStringKey.wsOperatingPoint: '- Operating point (system × pump curve): **{lps} L/s** @ **{m} m** ({pct} % of design flow) · {match} _(H_sys = static + k·Q² × pump curve — // VERIFY curve coefficients)_',
    RptStringKey.wsMatchStable: 'stable match',
    RptStringKey.wsMatchUnstable: '**unstable / hunting match**',
    RptStringKey.wsSystemCurve: '  - System curve: static {static} m + k·Q² · pump shutoff {shutoff} m _(representative curve, not certified pump data — // VERIFY)_',
    RptStringKey.wsNpsh: '  - NPSH: available **{avail} m** vs required ~{req} m · {cav} _(NPSH_required is a // VERIFY estimate, not a certified curve)_',
    RptStringKey.wsCavRisk: '**⚠ cavitation risk**',
    RptStringKey.wsCavAdequate: 'adequate margin',
    RptStringKey.wsDownfeed: '- Downfeed: {status}',
    RptStringKey.wsDownfeedGravity: '**gravity sufficient**',
    RptStringKey.wsDownfeedBooster: 'booster **+{m} m**',
    RptStringKey.wsHotWaterRecirc: '- Hot-water recirculation: **{lps} L/s** · return loop {len} m · head {head} m · pump {kw} kW · return {c} °C',
    RptStringKey.wsWaterHeater: '- Water heater {tag}: {n} fixtures ({col} column) · {hourly} L/h x {df} = recovery **{rec} L/h** · storage {rec} x {sf} = {st} L -> **{tank} L** · {kwreq} kW required -> **{kw} kW** element ({ph}) _(ASHRAE fixture demand — // VERIFY)_',
    RptStringKey.wsTankFill: '- Tank {tag} ({kind}): capacity {cap} · refill {h} h · fill flow **{lps} L/s** (capacity / refill time) _(// VERIFY refill time)_',
    RptStringKey.wsTankFillUnset: '- Tank {tag} ({kind}): capacity not set · refill {h} h · fill pipe sized on the peak demand it distributes',
    RptStringKey.wsTankKindGround: 'ground tank',
    RptStringKey.wsTankKindRoof: 'roof tank',
    RptStringKey.wsMainsPressure: '- Mains at meter {meter} -> {tank}: available **{avail} m**, required **{req} m** (lift {lift} + feed friction {fric} at {lps} L/s + inlet residual {res}); head left at the tank inlet {inlet} m · {verdict} _(// VERIFY mains pressure)_',
    RptStringKey.wsMainsShort: 'INSUFFICIENT',
    RptStringKey.wsDailyDemand: '- Daily water demand: {pop} persons x {lpd} L/person/day = **{m3} m3/day** · average draw {lps} L/s _(// VERIFY per-person figure)_',
    RptStringKey.wsDailyDemandBasis: '- Daily demand basis: {use}, {lpd} L/{unit}/day (SNI 03-7065-2005 Tabel 1) _(// VERIFY secondary sources)_',
    RptStringKey.wsReserveTank: '- Storage {tag} ({kind}): {cap}{fire} -> {dom} domestic',
    RptStringKey.wsReserveFireShare: ' less the fire reserve {fire} L',
    RptStringKey.wsReserveTotal: '- Water reserve: **{m3}** stored / daily demand = **{days}** _(informational, no threshold)_',
    RptStringKey.wsReserveDays: '{d} days',
    RptStringKey.wsReserveDaysHours: '{d} days ({h} h)',
    RptStringKey.wsReserveNoDemand: 'no figure (population not set)',
    RptStringKey.wsReserveExcluded: '- The reserve excludes {n} tank(s) with no capacity set: {tags}',
    RptStringKey.wsLegionella: '  - ⚠ Modelled return temperature {c} °C is below the anti-Legionella floor (~55 °C). Reduce the loop temperature drop or add trace heating. _(general guidance — // VERIFY vs SNI)_',
    RptStringKey.tblZoneFloors: 'Zone (floors)',
    RptStringKey.tblTopResidual: 'Top residual (kPa)',
    RptStringKey.tblBottomStatic: 'Bottom static (kPa)',
    RptStringKey.tblWithinLimit: 'Within limit',
    RptStringKey.fireSprinklerKey: 'Sprinkler ({hazard}):',
    RptStringKey.fireSprinklerValue: '**{lps} L/s** over {count} heads',
    RptStringKey.fireRemoteAreaKey: 'Remote-area head (K = {k}):',
    RptStringKey.fireRemoteAreaValue: '{lpm} L/min @ **{bar} bar** (min {minbar} bar) · branch friction {fric} m · **{verdict}** _(K-factor + min head pressure — general practice, // VERIFY)_',
    RptStringKey.fireRemoteAreaVerdictOk: 'Remote head OK',
    RptStringKey.fireRemoteAreaVerdictUnder: 'Remote head under-pressure',
    RptStringKey.fireRemoteAreaVerdictGoverned: 'Remote head OK - demand governed by head minimum pressure, not density',
    RptStringKey.fireStandpipeKey: 'Standpipe:',
    RptStringKey.fireStandpipeValue: '**{lps} L/s** · fire pump {m} m · {kw} kW shaft at rated point · min riser {mm} mm',
    RptStringKey.firePumpKey: 'Fire-pump rating curve (NFPA 20, {des} pump):',
    RptStringKey.firePumpDuty: 'duty',
    RptStringKey.firePumpStandby: 'standby',
    RptStringKey.firePumpValue: 'rated {rated} L/s @ {head} m · churn {churn} m (140 %) · 150 % flow @ {overload} m (65 %) · motor **{motor} kW** · **{verdict}** _(curve acceptance ratios — NFPA 20 limits, // VERIFY)_',
    RptStringKey.firePumpVerdictOversized: 'Motor above standard frame range - specify a custom motor or duty pairs',
    RptStringKey.firePumpVerdictWithin: 'Motor within standard frame range',
    RptStringKey.fireOverPressureKey: 'Component pressure (churn)',
    RptStringKey.fireOverPressureSystemKey: 'Component pressure (churn), {tag}',
    RptStringKey.fireOverPressureValue: '{churn} kPa at churn exceeds the {limit} kPa (175 psi) rating of standard fire components{share} - upsize the index pipe or zone the system (VERIFY)',
    RptStringKey.fireStandpipeOverPressureValue: '{churn} kPa at churn exceeds the {limit} kPa (350 psi) maximum standpipe system pressure{share} - split the standpipe into pressure zones (VERIFY)',
    RptStringKey.fireOverPressureShare: ' (friction {pct} % of the rated head)',
    RptStringKey.fireOutletStaticKey: 'Pressure-regulating hose valves, {tag} {floors}',
    RptStringKey.fireOutletStaticValue: '{max}..{min} kPa static at pump churn exceeds the {limit} kPa (175 psi) hose connection limit (NFPA 14 7.2.3.2) - each outlet is a pressure-regulating hose valve set to 690 kPa residual (VERIFY)',
    RptStringKey.firePressureClassKey: 'Fire pipework pressure class, {tag}',
    RptStringKey.firePressureClassValue: '{cls}: working pressure {churn} kPa at pump churn (pipe, valves and fittings downstream of the pump; standard <= 1210, PN16 <= 1600, PN25 <= 2413 kPa) (VERIFY)',
    RptStringKey.fireTankReserveKey: 'Fire-water reserve, {tank}',
    RptStringKey.fireTankReserveValue: '{flow} L/s x {min} min = {need} L ({m3} m3); tank {cap}{verdict} (VERIFY durations)',
    RptStringKey.fireTankReserveUnset: 'capacity not set',
    RptStringKey.fireTankReserveOk: ' - OK',
    RptStringKey.fireTankReserveShort: ' - below the reserve',
    RptStringKey.fireZoneKey: 'Fire zone {n} ({floors})',
    RptStringKey.fireZoneValue: '{tag}: rated {lps} L/s @ {head} m, motor {motor} kW; churn {churn} kPa ({psi} psi) at the pump; {cls}',
    RptStringKey.fireZoneRelayKey: 'Fire zone {n} relay duty (fills {tank})',
    RptStringKey.fireZoneRelayValue: 'own zone {ownq} L/s @ {ownh} m; break-tank fill {fillq} L/s @ {fillh} m (lift + fill friction + 5 m inlet); flow set by {flowby}, head by {headby}',
    RptStringKey.fireZoneGovernsOwn: 'the own zone',
    RptStringKey.fireZoneGovernsFill: 'the fill',
    RptStringKey.fireZoneBreakTankKey: 'Fire zone {n} break tank, {tank}',
    RptStringKey.fireZoneBreakTankValue: '{flow} L/s x {min} min = {need} L required; tank {cap}{verdict}{fill} (VERIFY)',
    RptStringKey.fireZoneFillPipe: '; fill {lps} L/s on DN{mm}',
    RptStringKey.fireHoseStationResidualKey: 'Hose reel residual, {tag} {floors}',
    RptStringKey.fireHoseStationResidualValue: '{max}..{min} kPa at the rated flow exceeds the {limit} kPa (100 psi) hose station limit (NFPA 14 7.2.3.1) - fit a PRV at each reel (VERIFY)',
    RptStringKey.fireJockeyKey: 'Jockey pump:',
    RptStringKey.fireZoneJockeyKey: 'Jockey pump, fire zone {n}:',
    RptStringKey.esFireZoneService: '{svc} - zone {n}',
    RptStringKey.fireJockeyValue: '{lps} L/s @ {m} m (pressure maintenance){standby}',
    RptStringKey.fireJockeyStandby: ' · standby pump recommended',
    RptStringKey.hvacTrunkAirflow: 'Trunk airflow:',
    RptStringKey.hvacFanStatic: 'Fan total static:',
    RptStringKey.hvacFanMotor: 'Fan motor:',
    RptStringKey.hvacExhaustAirflow: 'Exhaust airflow:',
    RptStringKey.hvacExhaustStatic: 'Exhaust fan total static:',
    RptStringKey.hvacExhaustMotor: 'Exhaust fan motor:',
    RptStringKey.hvacFanUnitValue: '**{lps} L/s** · total static {pa} Pa · motor **{kw} kW**',
    RptStringKey.hvacOperatingPoint: 'Operating point (system × fan curve):',
    RptStringKey.hvacOperatingPointValue: '**{lps} L/s** @ **{pa} Pa** ({pct} % of design flow) · {match} · fan shutoff {shutoff} Pa _(Δp_sys = k·Q² × fan curve — // VERIFY curve coefficients)_',
    RptStringKey.hvacAirBalance: 'Air balance:',
    RptStringKey.hvacAirBalanceValue: 'supply {sup} L/s vs return {ret} L/s',
    RptStringKey.stormRainfall: 'Design rainfall intensity:',
    RptStringKey.stormRunoffC: 'Runoff coefficient C:',
    RptStringKey.stormRunoffCValue: '**{c}** _(surface/region-dependent — // VERIFY vs SNI)_',
    RptStringKey.tblLengthM: 'Length (m)',
    RptStringKey.tblSegments: 'Segments',
    RptStringKey.tblMaterial: 'Material',
    RptStringKey.bomRiser: 'riser',
    RptStringKey.bomRun: 'run',
    RptStringKey.tblFitting: 'Fitting',
    RptStringKey.tblCount: 'Count',
    RptStringKey.calcClosingNote: '_Sizes are auto-calculated to SNI velocity/demand rules. Confirm all UNVERIFIED values and review against the applicable SNI before use._',
    RptStringKey.headingRunSchedule: 'Run / riser schedule',
    RptStringKey.tblFixtureUnits: 'UBAP/DFU',
    RptStringKey.tblFlowLps: 'Flow (L/s)',
    RptStringKey.tblVelocityMs: 'Vel (m/s)',
    RptStringKey.runScheduleStackRaised: '_Stack raised to match branch: {tags} — the stack was sized up to the largest branch entering it (a stack is never smaller than a branch it receives)._',
    RptStringKey.svcColdWater: 'Cold water',
    RptStringKey.svcHotWater: 'Hot water',
    RptStringKey.svcDrainage: 'Drainage',
    RptStringKey.svcVent: 'Vent',
    RptStringKey.svcRainwater: 'Rainwater',
    RptStringKey.svcSupplyAir: 'Supply air',
    RptStringKey.svcReturnAir: 'Return air',
    RptStringKey.svcExhaust: 'Exhaust',
    RptStringKey.svcSprinkler: 'Sprinkler',
    RptStringKey.svcHydrant: 'Hydrant',
    RptStringKey.elecTitle: 'Electrical calculation report — {name}',
    RptStringKey.elecDate: 'Date:',
    RptStringKey.elecStandard: 'Standard:',
    RptStringKey.edbSupply: 'Supply:',
    RptStringKey.edbConnectedLoad: 'Connected load:',
    RptStringKey.edbConnectedLoadValue: '**{w} W** · diversified demand **{dw} W** ({kva} kVA)',
    RptStringKey.edbConnectedInclUps: ' (incl. UPS input losses)',
    RptStringKey.edbEarthingSystem: 'Earthing system:',
    RptStringKey.edbOriginFault: 'Origin fault level:',
    RptStringKey.edbOriginFaultValue: '**{ka} kA**{ct} (busbar short-circuit-withstand basis)',
    RptStringKey.edbClearingTime: ' · clearing time **{s} s**',
    RptStringKey.edbClearingTimeKey: 'Busbar clearing time:',
    RptStringKey.edbServiceSectionKey: 'Service-entrance rating:',
    RptStringKey.edbServiceSectionValue: '**{kva} kVA per section** (dual transformer, coupler normally open — {total} kVA declared in total)',
    RptStringKey.edbClearingTimeValue: '**{s} s**',
    RptStringKey.edbFaultBasisExplicit: ' · _project setting_',
    RptStringKey.edbFaultBasisEstimate: ' · _estimated from the declared service size (// VERIFY)_',
    RptStringKey.edbFaultBasisDefault: ' · _default — no service declared_',
    RptStringKey.edbFaultBasisSupplyStudy: ' · _estimated from the transformer the supply study selects for the demand (// VERIFY)_',
    RptStringKey.edbFaultBasisGenerator: " · _estimated from the generator's alternator (S / (sqrt3 x 400 V x Xd''), Xd'' {xd} p.u.; the alternator datasheet governs) (// VERIFY)_",
    RptStringKey.edbFaultBasisInverter: ' · _estimated from the solar inverter ({m} x rated current, current-limited; the inverter datasheet governs) (// VERIFY)_',
    RptStringKey.headingSupplySummary: 'Supply summary',
    RptStringKey.ssSystem: 'System:',
    RptStringKey.ssDiversifiedDemand: 'Diversified demand:',
    RptStringKey.ssOriginDemand: 'Origin diversified demand:',
    RptStringKey.ssMvProtection: 'MV transformer protection:',
    RptStringKey.headingPanels: 'Panels',
    RptStringKey.panelIncomer: '- Incomer: {rating} {class} {poles}P',
    RptStringKey.panelMainBusbar: '- Main busbar: {geom}, ampacity {amp} — governed by {reason}',
    RptStringKey.busbarReasonWithstand: 'short-circuit withstand',
    RptStringKey.busbarReasonContinuous: 'continuous current',
    RptStringKey.panelWithstand: '  - Withstand: fault {fault} kA for {dur} s, Icw {icw} kA, margin {margin} kA ({verdict})',
    RptStringKey.panelBusbarSections: '- Busbar sections: {n} (radial split, IEC 61439-1)',
    RptStringKey.panelNeutralBar: '- Neutral bar: {n} mm²{oversize}, PE bar: {pe} mm²',
    RptStringKey.panelNeutralOversize: ' (×{f} triplen oversize)',
    RptStringKey.panelDemand: '- Demand: connected {c} W, diversified {d} W, {a}',
    RptStringKey.panelDemandCurrentSplit: '{div} diversified (max phase {undiv} undiversified)',
    RptStringKey.panelPhaseBalance: '- Phase balance: L1 {l1} A · L2 {l2} A · L3 {l3} A (imbalance {imb} %)',
    RptStringKey.tblWay: 'Way',
    RptStringKey.tblIb: 'Ib',
    RptStringKey.tblPhase: 'Phase',
    RptStringKey.tblBreaker: 'Breaker',
    RptStringKey.tblCable: 'Cable',
    RptStringKey.tblLength: 'Length',
    RptStringKey.tblVdropCum: 'Vdrop (cum)',
    RptStringKey.tblRcd: 'RCD',
    RptStringKey.headingEarthing: 'Earthing',
    RptStringKey.eMainEarthing: 'Main earthing conductor:',
    RptStringKey.eMainBonding: 'Main bonding conductor:',
    RptStringKey.eElectrodeTarget: 'Electrode resistance target:',
    RptStringKey.headingPowerOneLine: 'Power one-line',
    RptStringKey.headingSourceInterlocks: 'Source interlocks',
    RptStringKey.headingWarnings: 'Warnings',
    RptStringKey.headingUnverifiedElec: 'Unverified values',
    RptStringKey.unverifiedElecIntro: 'These values are not yet confirmed verbatim against the official PUIL/SNI clause and should be verified before construction:',
    RptStringKey.mepTitle: 'MEP Building-Services Report — {name}',
    RptStringKey.mepGenerated: '_Generated {date} · iSystem_',
    RptStringKey.mepUnifiedIntro: 'Unified mechanical · electrical · plumbing report.',
    RptStringKey.mepMechStandard: 'Mechanical / plumbing standard:',
    RptStringKey.mepElecStandard: 'Electrical standard:',
    RptStringKey.mepHeadingMechPlumb3: 'Mechanical / plumbing',
    RptStringKey.mepHeadingElectrical: 'Electrical',
    RptStringKey.mepHeadingMechPlumb1: 'Mechanical & plumbing',
    RptStringKey.headingComplianceSummary: 'Compliance summary',
    RptStringKey.complianceReviewed: '_Reviewed {date} — overall: **{verdict}**_',
    RptStringKey.compliancePass: 'PASS',
    RptStringKey.complianceReviewRequired: 'REVIEW REQUIRED',
    RptStringKey.complianceItemReview: 'REVIEW',
    RptStringKey.tblCheck: 'Check',
    RptStringKey.tblVerdict: 'Verdict',
    RptStringKey.tblDetail: 'Detail',
    RptStringKey.headingEquipmentSchedule: 'Equipment schedule',
    RptStringKey.esProjectDate: '**Project:** {name}  \n**Date:** {date}\n\n',
    RptStringKey.esNoEquipment: '_(no equipment scheduled)_',
    RptStringKey.catPumps: 'Pumps',
    RptStringKey.catFans: 'Fans',
    RptStringKey.catAirHandling: 'Air-handling (AHU / FCU / AC)',
    RptStringKey.catPanels: 'Electrical panels',
    RptStringKey.catTransformer: 'Transformer',
    RptStringKey.catGenerator: 'Standby generator',
    RptStringKey.catCapacitorBank: 'Capacitor bank',
    RptStringKey.catDistributedSource: 'Battery, PV & inverters',
    RptStringKey.catTanks: 'Tanks',
    RptStringKey.catWaterHeaters: 'Water heaters',
    RptStringKey.esWaterHeaterService: 'Hot water ({fixtures} fixtures)',
    RptStringKey.esWaterHeaterDuty: '{recovery} L/h recovery, {storage} L storage required',
    RptStringKey.esWaterHeaterSize: '{tank} L tank, {kw} kW element ({phases})',
    RptStringKey.tblTag: 'Tag',
    RptStringKey.tblDuty: 'Duty',
    RptStringKey.tblModelSpec: 'Model / spec',
    RptStringKey.tblQty: 'Qty',
    RptStringKey.esClosingNote: '_Model / spec is a placeholder for the engineer to complete from the selected manufacturer datasheet; iSystem sizes the duty, not the catalogue model._',
    RptStringKey.sysThreePhase: '3-phase',
    RptStringKey.sysSinglePhase: '1-phase',
    RptStringKey.esPanelService: '{system} distribution',
    RptStringKey.esPanelDuty: '{kw} kW demand',
    RptStringKey.esPanelSize: '{a} A incomer',
    RptStringKey.esMotorSize: '{kw} kW motor',
    RptStringKey.esRoomEstimateNoDucts: 'estimate (no ducts drawn)',
    RptStringKey.esRoomEstimateRoomOnly: 'estimate (room only)',
    RptStringKey.esAcDuty: '{btu} BTU/h cooling ({pk} PK)',
    RptStringKey.esAcSize: '{kw} kW input',
    RptStringKey.esTransformerService: 'Distribution transformer',
    RptStringKey.esGeneratorService: 'Standby generator',
    RptStringKey.esGeneratorPrimeService: 'Prime generator',
    RptStringKey.esCapBankService: 'PF-correction bank',
    RptStringKey.esBatteryService: 'Battery energy storage',
    RptStringKey.esPvService: 'Solar PV array',
    RptStringKey.esInverterService: 'Inverter',
    RptStringKey.esCapBankRecommendedService: 'PF-correction bank (APFC, recommended)',
    RptStringKey.esCapBankApfcDuty: '{kvar} APFC, {steps} steps{detuned}',
    RptStringKey.esCapBankDetuned: ', detuned',
    RptStringKey.esAcCassette: 'Cassette AC',
    RptStringKey.esAcSplitWall: 'Split wall AC',
    RptStringKey.esAcDucted: 'Ducted AC',
    RptStringKey.esRoofTankService: 'Roof tank (water storage)',
    RptStringKey.esGroundTankService: 'Ground tank (water storage)',
    RptStringKey.esFireBreakTankService: 'Fire break tank (fire zone relay)',
    RptStringKey.esTankCapacityUnset: 'capacity not set',
    RptStringKey.esTankCapacityUnsetNote: '(*) Tank capacity not set: enter the tank volume to state its duty.',
    RptStringKey.esTankCapacityAutoNote: '(auto) = sized by the app from daily demand; not entered.',
    RptStringKey.earthNoteTnCs: 'Combined PEN from the source, split into separate N and PE at the origin. Common PLN practice.',
    RptStringKey.earthNoteTnS: 'Separate neutral and protective conductors throughout the installation.',
    RptStringKey.earthNoteTt: 'Installation earthed via a local electrode; requires RCD protection. Common for standalone/rural sites.',
    RptStringKey.earthTailRcd: ' Earth-fault loop impedance is high, so an RCD provides fault protection on every final circuit.',
    RptStringKey.earthTailOcpd: ' Overcurrent devices clear earth faults; RCDs are still required for socket-outlets and special locations.',
    RptStringKey.stormRainfallValue: '**{mm} mm/hr**',
    RptStringKey.pdfPreparedBy: 'Prepared by',
    RptStringKey.pdfCheckedBy: 'Checked by',
    RptStringKey.pdfApprovedBy: 'Approved by',
    RptStringKey.pdfPageOf: 'Page {x} of {y}',
    RptStringKey.docCalcReport: 'MEP Calculation Report',
    RptStringKey.docMepReport: 'MEP Building-Services Report',
    RptStringKey.docEquipSchedule: 'Equipment Schedule',
    RptStringKey.headingDrawings: 'Drawings',
    RptStringKey.capMechRiser: 'Mechanical riser single-line diagram',
    RptStringKey.capElecSld: 'Electrical single-line diagram',
    RptStringKey.untitledProject: 'Untitled project',
    RptStringKey.feedUpfeed: 'Upfeed pump',
    RptStringKey.feedDownfeed: 'Roof-tank downfeed',
    RptStringKey.feedBoosterNoTank: 'Booster pump (no roof tank)',
    RptStringKey.feedDirectMains: 'Direct mains',
    RptStringKey.esSvcDomesticWater: 'Domestic water supply',
    RptStringKey.esSvcFireStandpipe: 'Fire standpipe pump',
    RptStringKey.esSvcMechVent: 'Mechanical ventilation',
    RptStringKey.esSvcExhaustVent: 'Exhaust ventilation',
    RptStringKey.esSvcTransferPump: 'Transfer pump (ground tank to roof tank)',
    RptStringKey.esSvcSewageEjector: 'Sewage ejector (pit to building drain)',
    RptStringKey.esSvcSewageEjectorStandby: 'Sewage ejector (standby)',
    RptStringKey.esSvcHwRecirc: 'Hot-water recirculation',
    RptStringKey.esSvcDomesticWaterStandby: 'Domestic water supply (standby)',
    RptStringKey.esSvcTransferPumpStandby: 'Transfer pump (standby)',
    RptStringKey.esSvcHwRecircStandby: 'Hot-water recirculation (standby)',
    RptStringKey.warnLeadIn: '[{code}] ',
    RptStringKey.lkGeneral: 'general',
    RptStringKey.lkLighting: 'lighting',
    RptStringKey.lkSocket: 'socket',
    RptStringKey.lkHeating: 'heating',
    RptStringKey.lkHvac: 'HVAC',
    RptStringKey.lkMotor: 'motor',
    RptStringKey.lkPump: 'pump',
    RptStringKey.lkEvCharger: 'EV charger',
    RptStringKey.lkWelding: 'welding',
    RptStringKey.lkCapacitor: 'capacitor',
    RptStringKey.lkUps: 'UPS',
    RptStringKey.lkSpare: 'spare',
    RptStringKey.lkFeeder: 'feeder',
    RptStringKey.pnUtility: 'utility',
    RptStringKey.pnGenerator: 'generator',
    RptStringKey.pnAts: 'ATS',
    RptStringKey.pnCos: 'COS',
    RptStringKey.olMainLvBus: 'Main LV bus',
    RptStringKey.olMainPanel: 'Main panel',
    RptStringKey.olPlnUtility: 'PLN utility',
    RptStringKey.olGenerator: 'Generator',
    RptStringKey.olEssentialBus: 'Essential bus',
    RptStringKey.olHybridInverter: 'Hybrid inverter',
    RptStringKey.olSolarArray: 'Solar array',
    RptStringKey.olBattery: 'Battery',
    RptStringKey.olPvInverter: 'PV inverter',
    RptStringKey.olBatteryInverter: 'Battery inverter',
    RptStringKey.olUpsCriticalBus: 'UPS / critical bus',
    RptStringKey.olManualChangeover: 'manual changeover',
    RptStringKey.olTransferSwitch: 'transfer switch',
    RptStringKey.olVoltsLv: '{v} V LV',
    RptStringKey.olNoteLead: '(note in English) ',
    RptStringKey.esSvcFireSprinkler: 'Fire sprinkler pump',
    RptStringKey.esSvcFireStandbyPump: 'Fire pump (standby)',
    RptStringKey.esSvcFireJockeyPump: 'Fire jockey pump',
    RptStringKey.esSvcFireTransferPump: 'Fire tank transfer pump',
    RptStringKey.dbDrainageSlope: 'Drainage design slope:',
    RptStringKey.dbDrainageSlopeValue: '**1:{n}** (Manning n {manning}, design fill {fill})',
    RptStringKey.pnPv: 'PV array',
    RptStringKey.pnPvInverter: 'PV inverter',
    RptStringKey.pnBattery: 'battery',
    RptStringKey.pnBatteryInverter: 'battery inverter',
    RptStringKey.pnHybridInverter: 'hybrid inverter',
    RptStringKey.pnBus: 'bus',
    RptStringKey.pnMainPanel: 'main panel',
    RptStringKey.pnTransformer: 'transformer',
    RptStringKey.pnCapacitor: 'capacitor bank',
    RptStringKey.ilMechanical: 'mechanical',
    RptStringKey.ilElectrical: 'electrical',
    RptStringKey.hazLight: 'LH light hazard',
    RptStringKey.hazOh1: 'OH1 ordinary hazard group 1',
    RptStringKey.hazOh2: 'OH2 ordinary hazard group 2',
    RptStringKey.hazExtra: 'EH extra hazard',
    RptStringKey.fitElbow: 'elbow',
    RptStringKey.fitTee: 'tee',
    RptStringKey.fitCross: 'cross',
    RptStringKey.fitReducer: 'reducer',
    RptStringKey.mqTitle: '# MEP proposal — {project}',
    RptStringKey.mqMechBom: '## Mechanical bill of materials',
    RptStringKey.mqElecBom: '## Electrical bill of materials',
    RptStringKey.mqMechHead: '| Qty | Unit | Item | Unit ({cur}) | Total ({cur}) |',
    RptStringKey.mqElecHead: '| Qty | Category | Description | SKU | Unit ({cur}) | Total ({cur}) |',
    RptStringKey.mqUnpriced: '(unpriced)',
    RptStringKey.mqQuotation: '## Quotation',
    RptStringKey.mqQuoteHead: '| Item | Amount ({cur}) |',
    RptStringKey.mqMechMaterial: 'Mechanical material',
    RptStringKey.mqElecMaterial: 'Electrical material',
    RptStringKey.mqMaterialSubtotal: 'Material subtotal',
    RptStringKey.mqLabour: 'Labour ({h} h)',
    RptStringKey.mqOverhead: 'Overhead',
    RptStringKey.mqContingency: 'Contingency',
    RptStringKey.mqMargin: 'Margin',
    RptStringKey.mqGrandTotal: 'Grand total',
    RptStringKey.mqUnmeasuredNote: '> {n} mechanical line(s) include runs on an uncalibrated sheet, measured at 0 m: their metres, material and labour are understated until the sheet is calibrated.',
    RptStringKey.mqUnpricedNote: '> {n} line(s) are unpriced (no price in the pricelist) and are excluded from the material subtotal ({mech} mechanical, {elec} electrical).',
    RptStringKey.mqAssumedNote: "> {n} mechanical line(s) are assumptions the calculation relies on but the drawing does not show (marked 'assumed'): confirm them before ordering.",
    RptStringKey.mqEquipmentNote: '> {n} scheduled equipment item(s) (pumps, tanks, air units, fans, AC units) are listed by duty and priced per piece; an unpriced item is excluded from the subtotal.',
    RptStringKey.sevError: 'ERROR',
    RptStringKey.sevWarn: 'WARN',
    RptStringKey.sevInfo: 'INFO',
    RptStringKey.phaseCell3ph: '3ph',
    RptStringKey.olGenStandby: 'Standby',
    RptStringKey.olGenSizing: 'Genset sizing: {kva} kVA, governed by {reason} (running {run} kVA, motor start {start} kVA{ads})',
    RptStringKey.olGenStepLoad: 'Genset step load on transfer: {step} kW in one step vs the allowable first step {allow} kW ({pct} % of {rated} kW rated) — {verdict}',
    RptStringKey.olGenStepLoadOk: 'OK',
    RptStringKey.olGenStepLoadStaged: 'above it: stage the pick-up (load-shed groups, timed starters)',
    RptStringKey.olGenSizingRunning: 'the running load',
    RptStringKey.olGenSizingMotorStart: 'motor start',
    RptStringKey.olGenSizingDisconnection: 'disconnection (ADS on the alternator fault)',
    RptStringKey.olGenPrime: 'Prime (continuous)',
    RptStringKey.fireSystemPumpKey: '{tag} — {system} pump rating curve (NFPA 20):',
    RptStringKey.fireSystemSprinkler: 'sprinkler',
    RptStringKey.fireSystemStandpipe: 'standpipe',
    RptStringKey.fireSystemTransfer: 'tank transfer',
    RptStringKey.fireGravityKey: 'Gravity fire supply ({system}, no pump):',
    RptStringKey.fireGravityValue: '{lps} L/s · head available {avail} m vs required {need} m · {verdict}',
    RptStringKey.fireGravityOk: 'OK',
    RptStringKey.fireGravityShort: 'SHORT - add a fire pump',
    RptStringKey.fireDryKey: 'Dry fire supply ({system}, brigade-fed):',
    RptStringKey.fireDryValue: '{lps} L/s · {m} m ({kpa} kPa) required at the fire department connection',
    RptStringKey.headingDocumentControl: 'Document control',
    RptStringKey.dcProjectAddress: 'Project address:',
    RptStringKey.dcOwner: 'Owner:',
    RptStringKey.dcClient: 'Client:',
    RptStringKey.dcConsultant: 'Consultant:',
    RptStringKey.dcDocNumber: 'Document number:',
    RptStringKey.dcRevisionTag: 'Revision:',
    RptStringKey.dcIssueStatus: 'Issue status:',
    RptStringKey.dcPreparedBy: 'Prepared by:',
    RptStringKey.dcCheckedBy: 'Checked by:',
    RptStringKey.dcApprovedBy: 'Approved by:',
    RptStringKey.headingRoomAirCooling: 'Room air & cooling loads',
    RptStringKey.tblRoom: 'Room',
    RptStringKey.tblAreaM2: 'Area (m2)',
    RptStringKey.tblAch: 'ACH',
    RptStringKey.tblAirflowLps: 'Airflow (L/s)',
    RptStringKey.tblCoolingKw: 'Cooling (kW)',
    RptStringKey.tblCoolingPk: 'Unit (PK)',
    RptStringKey.tblEquipmentDuty: 'Equipment duty',
    RptStringKey.headingDrainageVentStorm: 'Drainage, vent & rainwater',
    RptStringKey.headingUnverifiedStandards: 'Unverified Standards (// VERIFY)',
    RptStringKey.unverifiedStandardsIntro: 'The following engineering parameters carry // VERIFY honesty flags in SniProfile, SniVentilationProfile, and PuilProfile and must be confirmed against official clause text before statutory submission:',
    RptStringKey.tblDiscipline: 'Profile / Standard',
    RptStringKey.tblCitation: 'Citation / Clause',
    RptStringKey.tblStatus: 'Verification Tier',
    RptStringKey.tblVerifyNote: 'Engineering Note (// VERIFY)',
    RptStringKey.headingDesignIssuesAck: 'Design Issues & Acknowledgements (IssueAck)',
    RptStringKey.issuesNone: 'No open design issues or unacknowledged advisories.',
    RptStringKey.tblSeverity: 'Severity',
    RptStringKey.tblIssueCode: 'Issue / Rule',
    RptStringKey.tblElement: 'Locator',
    RptStringKey.tblAckStatus: 'Status',
    RptStringKey.tblAuthorDate: 'Acknowledged By',
    RptStringKey.tblAckNote: 'Engineer Note',
    RptStringKey.ackStatusAcknowledged: 'ACKNOWLEDGED',
    RptStringKey.ackStatusOpen: 'OPEN',
}
kReportStringsEn = k_report_strings_en

k_report_strings_id: dict[RptStringKey, str] = {
    RptStringKey.headingDesignBasis: 'Dasar Perancangan',
    RptStringKey.headingRevisionHistory: 'Riwayat revisi',
    RptStringKey.tblDate: 'Tanggal',
    RptStringKey.tblDescription: 'Uraian',
    RptStringKey.tblService: 'Layanan',
    RptStringKey.tblType: 'Jenis',
    RptStringKey.tblSize: 'Ukuran',
    RptStringKey.verdictOk: 'OK',
    RptStringKey.verdictOver: 'LEBIH',
    RptStringKey.calcTitle: 'LAPORAN PERHITUNGAN MEP — {name}',
    RptStringKey.calcGenerated: '_Dibuat {date} · iSystem_',
    RptStringKey.calcStandardsBasis: '**Dasar standar:** {name}. Dirancang mengacu SNI 8153:2015; edisi 2025 telah terbit — perbedaan sedang ditinjau.',
    RptStringKey.headingUnverified: 'Nilai belum terverifikasi',
    RptStringKey.headingBuilding: 'Bangunan',
    RptStringKey.headingWaterSupply: 'Pasokan air',
    RptStringKey.headingPressureZones: 'Zona tekanan (PRV)',
    RptStringKey.headingFireProtection: 'Proteksi kebakaran',
    RptStringKey.headingHvac: 'HVAC (udara)',
    RptStringKey.headingStorm: 'Air hujan',
    RptStringKey.headingBom: 'Daftar material',
    RptStringKey.headingFittings: 'Sambungan (perkiraan)',
    RptStringKey.dbLevels: 'Lantai:',
    RptStringKey.dbLevelsValue: '**{count}**, tinggi total **{height} m**',
    RptStringKey.dbOccupancy: 'Kelas hunian:',
    RptStringKey.dbOccupancyValue: '**{label}** (beban unit fikstur UBAP / permintaan Hunter)',
    RptStringKey.dbFeedStrategy: 'Strategi pasokan air:',
    RptStringKey.dbTargetResidual: 'Target tekanan sisa fikstur:',
    RptStringKey.dbDesignRainfall: 'Curah hujan desain:',
    RptStringKey.dbDesignRainfallValue: '**{mm} mm/jam** · koefisien limpasan C **{c}** (metode rasional)',
    RptStringKey.dbFireProtection: 'Proteksi kebakaran:',
    RptStringKey.dbFireNoneModelled: 'tidak dimodelkan',
    RptStringKey.dbFireSprinkler: 'sprinkler',
    RptStringKey.dbFireStandpipe: 'pipa tegak / hidran',
    RptStringKey.occPrivate: 'Privat',
    RptStringKey.occPublic: 'Publik',
    RptStringKey.occAssembly: 'Pertemuan',
    RptStringKey.statusSecondary: ' _(sumber sekunder — konfirmasi terhadap pasal SNI)_',
    RptStringKey.statusNotSni: ' _(bukan pasal SNI — praktik rekayasa umum)_',
    RptStringKey.unverifiedAllVerified: 'Semua nilai standar yang digunakan telah diverifikasi terhadap teks sumber.',
    RptStringKey.unverifiedIntro: 'Nilai berikut bersifat sementara / bersumber sekunder dan HARUS dikonfirmasi terhadap standar resmi sebelum laporan ini digunakan untuk pengajuan:',
    RptStringKey.tblFloor: 'Lantai',
    RptStringKey.tblHeightM: 'Tinggi (m)',
    RptStringKey.tblElevationM: 'Elevasi (m)',
    RptStringKey.buildingTotalHeight: 'Tinggi total: **{height} m** untuk {levels} lantai.',
    RptStringKey.wsFeedStrategy: '- Strategi pasokan: **{strategy}**',
    RptStringKey.wsTargetResidual: '- Target tekanan sisa fikstur: **{kpa} kPa**',
    RptStringKey.wsPumpHead: '- Head pompa: **{m} m**',
    RptStringKey.wsPumpMotor: '- Motor pompa: **{kw} kW**',
    RptStringKey.wsPumpTagged: '- Pompa {tag} ({service}): **{lps} L/s @ {m} m**, motor **{kw} kW**',
    RptStringKey.wsOperatingPoint: '- Titik operasi (sistem × kurva pompa): **{lps} L/s** @ **{m} m** ({pct} % dari aliran desain) · {match} _(H_sys = statis + k·Q² × kurva pompa — // VERIFY koefisien kurva)_',
    RptStringKey.wsMatchStable: 'kecocokan stabil',
    RptStringKey.wsMatchUnstable: '**kecocokan tidak stabil / berayun**',
    RptStringKey.wsSystemCurve: '  - Kurva sistem: statis {static} m + k·Q² · shutoff pompa {shutoff} m _(kurva representatif, bukan data pompa tersertifikasi — // VERIFY)_',
    RptStringKey.wsNpsh: '  - NPSH: tersedia **{avail} m** vs dibutuhkan ~{req} m · {cav} _(NPSH_required adalah perkiraan // VERIFY, bukan kurva tersertifikasi)_',
    RptStringKey.wsCavRisk: '**⚠ risiko kavitasi**',
    RptStringKey.wsCavAdequate: 'margin memadai',
    RptStringKey.wsDownfeed: '- Aliran turun: {status}',
    RptStringKey.wsDownfeedGravity: '**gravitasi mencukupi**',
    RptStringKey.wsDownfeedBooster: 'booster **+{m} m**',
    RptStringKey.wsHotWaterRecirc: '- Resirkulasi air panas: **{lps} L/s** · loop balik {len} m · tinggi tekan {head} m · pompa {kw} kW · balik {c} °C',
    RptStringKey.wsWaterHeater: '- Pemanas air {tag}: {n} alat plambing (kolom {col}) · {hourly} L/jam x {df} = pemulihan **{rec} L/jam** · tampungan {rec} x {sf} = {st} L -> **{tank} L** · perlu {kwreq} kW -> elemen **{kw} kW** ({ph}) _(permintaan alat plambing ASHRAE — // VERIFY)_',
    RptStringKey.wsTankFill: '- Tangki {tag} ({kind}): kapasitas {cap} · pengisian {h} jam · debit pengisian **{lps} L/s** (kapasitas / waktu pengisian) _(// VERIFY waktu pengisian)_',
    RptStringKey.wsTankFillUnset: '- Tangki {tag} ({kind}): kapasitas belum diisi · pengisian {h} jam · pipa pengisi diukur dari kebutuhan puncak yang dibagikannya',
    RptStringKey.wsTankKindGround: 'tangki bawah',
    RptStringKey.wsTankKindRoof: 'tangki atap',
    RptStringKey.wsMainsPressure: '- PDAM di meter {meter} -> {tank}: tersedia **{avail} m**, dibutuhkan **{req} m** (angkat {lift} + gesekan pipa {fric} pada {lps} L/s + sisa tekanan inlet {res}); sisa head di inlet tangki {inlet} m · {verdict} _(// VERIFY tekanan PDAM)_',
    RptStringKey.wsMainsShort: 'TIDAK CUKUP',
    RptStringKey.wsDailyDemand: '- Kebutuhan air harian: {pop} orang x {lpd} L/orang/hari = **{m3} m3/hari** · pemakaian rata-rata {lps} L/s _(// VERIFY angka per orang)_',
    RptStringKey.wsDailyDemandBasis: '- Dasar kebutuhan harian: {use}, {lpd} L/{unit}/hari (SNI 03-7065-2005 Tabel 1) _(// VERIFY sumber sekunder)_',
    RptStringKey.wsReserveTank: '- Tampungan {tag} ({kind}): {cap}{fire} -> {dom} domestik',
    RptStringKey.wsReserveFireShare: ' dikurangi cadangan kebakaran {fire} L',
    RptStringKey.wsReserveTotal: '- Cadangan air: **{m3}** tersimpan / kebutuhan harian = **{days}** _(informasi, tanpa ambang)_',
    RptStringKey.wsReserveDays: '{d} hari',
    RptStringKey.wsReserveDaysHours: '{d} hari ({h} jam)',
    RptStringKey.wsReserveNoDemand: 'tanpa angka (jumlah penghuni belum diisi)',
    RptStringKey.wsReserveExcluded: '- Cadangan tidak menghitung {n} tangki tanpa kapasitas: {tags}',
    RptStringKey.wsLegionella: '  - ⚠ Suhu balik termodelkan {c} °C berada di bawah ambang anti-Legionella (~55 °C). Kurangi penurunan suhu loop atau tambahkan pemanas jejak. _(panduan umum — // VERIFY terhadap SNI)_',
    RptStringKey.tblZoneFloors: 'Zona (lantai)',
    RptStringKey.tblTopResidual: 'Sisa atas (kPa)',
    RptStringKey.tblBottomStatic: 'Statis bawah (kPa)',
    RptStringKey.tblWithinLimit: 'Dalam batas',
    RptStringKey.fireSprinklerKey: 'Sprinkler ({hazard}):',
    RptStringKey.fireSprinklerValue: '**{lps} L/s** untuk {count} kepala',
    RptStringKey.fireRemoteAreaKey: 'Head area terjauh (K = {k}):',
    RptStringKey.fireRemoteAreaValue: '{lpm} L/min @ **{bar} bar** (min {minbar} bar) · gesekan cabang {fric} m · **{verdict}** _(K-factor + tekanan head min — praktik umum, // VERIFY)_',
    RptStringKey.fireRemoteAreaVerdictOk: 'Head terjauh OK',
    RptStringKey.fireRemoteAreaVerdictUnder: 'Head terjauh kurang tekanan',
    RptStringKey.fireRemoteAreaVerdictGoverned: 'Head terjauh OK - kebutuhan ditentukan tekanan minimum head, bukan kerapatan',
    RptStringKey.fireStandpipeKey: 'Pipa tegak:',
    RptStringKey.fireStandpipeValue: '**{lps} L/s** · pompa pemadam {m} m · poros {kw} kW di titik rated · riser min {mm} mm',
    RptStringKey.firePumpKey: 'Kurva rating pompa pemadam (NFPA 20, pompa {des}):',
    RptStringKey.firePumpDuty: 'utama',
    RptStringKey.firePumpStandby: 'cadangan',
    RptStringKey.firePumpValue: 'rated {rated} L/s @ {head} m · churn {churn} m (140 %) · aliran 150 % @ {overload} m (65 %) · motor **{motor} kW** · **{verdict}** _(rasio penerimaan kurva — batas NFPA 20, // VERIFY)_',
    RptStringKey.firePumpVerdictOversized: 'Motor melebihi rentang frame standar - tentukan motor khusus atau pompa berpasangan',
    RptStringKey.firePumpVerdictWithin: 'Motor dalam rentang frame standar',
    RptStringKey.fireOverPressureKey: 'Tekanan komponen (churn)',
    RptStringKey.fireOverPressureSystemKey: 'Tekanan komponen (churn), {tag}',
    RptStringKey.fireOverPressureValue: '{churn} kPa saat churn melampaui rating {limit} kPa (175 psi) komponen kebakaran standar{share} - perbesar pipa indeks atau bagi sistem menjadi zona (VERIFY)',
    RptStringKey.fireStandpipeOverPressureValue: '{churn} kPa saat churn melampaui tekanan maksimum sistem pipa tegak {limit} kPa (350 psi){share} - bagi pipa tegak menjadi zona tekanan (VERIFY)',
    RptStringKey.fireOverPressureShare: ' (gesekan {pct} % dari head rated)',
    RptStringKey.fireOutletStaticKey: 'Katup selang pengatur tekanan, {tag} {floors}',
    RptStringKey.fireOutletStaticValue: '{max}..{min} kPa statis saat churn pompa melampaui batas {limit} kPa (175 psi) sambungan selang (NFPA 14 7.2.3.2) - setiap outlet adalah katup selang pengatur tekanan disetel ke residual 690 kPa (VERIFY)',
    RptStringKey.firePressureClassKey: 'Kelas tekanan pipa kebakaran, {tag}',
    RptStringKey.firePressureClassValue: '{cls}: tekanan kerja {churn} kPa pada churn pompa (pipa, katup dan fiting di hilir pompa; standar <= 1210, PN16 <= 1600, PN25 <= 2413 kPa) (VERIFY)',
    RptStringKey.fireTankReserveKey: 'Cadangan air kebakaran, {tank}',
    RptStringKey.fireTankReserveValue: '{flow} L/s x {min} menit = {need} L ({m3} m3); tangki {cap}{verdict} (VERIFY durasi)',
    RptStringKey.fireTankReserveUnset: 'kapasitas belum diisi',
    RptStringKey.fireTankReserveOk: ' - OK',
    RptStringKey.fireTankReserveShort: ' - di bawah cadangan',
    RptStringKey.fireZoneKey: 'Zona kebakaran {n} ({floors})',
    RptStringKey.fireZoneValue: '{tag}: rating {lps} L/s @ {head} m, motor {motor} kW; churn {churn} kPa ({psi} psi) di pompa; {cls}',
    RptStringKey.fireZoneRelayKey: 'Tugas relai zona kebakaran {n} (mengisi {tank})',
    RptStringKey.fireZoneRelayValue: 'zona sendiri {ownq} L/s @ {ownh} m; pengisian tangki antara {fillq} L/s @ {fillh} m (angkat + gesekan pengisian + 5 m inlet); debit ditentukan oleh {flowby}, head oleh {headby}',
    RptStringKey.fireZoneGovernsOwn: 'zona sendiri',
    RptStringKey.fireZoneGovernsFill: 'pengisian',
    RptStringKey.fireZoneBreakTankKey: 'Tangki antara zona kebakaran {n}, {tank}',
    RptStringKey.fireZoneBreakTankValue: '{flow} L/s x {min} menit = {need} L dibutuhkan; tangki {cap}{verdict}{fill} (VERIFY)',
    RptStringKey.fireZoneFillPipe: '; pengisian {lps} L/s pada DN{mm}',
    RptStringKey.fireHoseStationResidualKey: 'Residual gulungan selang, {tag} {floors}',
    RptStringKey.fireHoseStationResidualValue: '{max}..{min} kPa pada laju aliran rating melampaui batas {limit} kPa (100 psi) stasiun selang (NFPA 14 7.2.3.1) - pasang PRV di setiap gulungan (VERIFY)',
    RptStringKey.fireJockeyKey: 'Pompa jockey:',
    RptStringKey.fireZoneJockeyKey: 'Pompa jockey, zona kebakaran {n}:',
    RptStringKey.esFireZoneService: '{svc} - zona {n}',
    RptStringKey.fireJockeyValue: '{lps} L/s @ {m} m (pemeliharaan tekanan){standby}',
    RptStringKey.fireJockeyStandby: ' · disarankan pompa cadangan',
    RptStringKey.hvacTrunkAirflow: 'Aliran udara utama:',
    RptStringKey.hvacFanStatic: 'Statis total kipas:',
    RptStringKey.hvacFanMotor: 'Motor kipas:',
    RptStringKey.hvacExhaustAirflow: 'Aliran udara buang:',
    RptStringKey.hvacExhaustStatic: 'Statis total kipas buang:',
    RptStringKey.hvacExhaustMotor: 'Motor kipas buang:',
    RptStringKey.hvacFanUnitValue: '**{lps} L/s** · statis total {pa} Pa · motor **{kw} kW**',
    RptStringKey.hvacOperatingPoint: 'Titik operasi (sistem × kurva kipas):',
    RptStringKey.hvacOperatingPointValue: '**{lps} L/s** @ **{pa} Pa** ({pct} % dari aliran desain) · {match} · shutoff kipas {shutoff} Pa _(Δp_sys = k·Q² × kurva kipas — // VERIFY koefisien kurva)_',
    RptStringKey.hvacAirBalance: 'Keseimbangan udara:',
    RptStringKey.hvacAirBalanceValue: 'suplai {sup} L/s vs balik {ret} L/s',
    RptStringKey.stormRainfall: 'Intensitas curah hujan desain:',
    RptStringKey.stormRunoffC: 'Koefisien limpasan C:',
    RptStringKey.stormRunoffCValue: '**{c}** _(bergantung permukaan/wilayah — // VERIFY terhadap SNI)_',
    RptStringKey.tblLengthM: 'Panjang (m)',
    RptStringKey.tblSegments: 'Segmen',
    RptStringKey.tblMaterial: 'Material',
    RptStringKey.bomRiser: 'riser',
    RptStringKey.bomRun: 'saluran',
    RptStringKey.tblFitting: 'Sambungan',
    RptStringKey.tblCount: 'Jumlah',
    RptStringKey.calcClosingNote: '_Ukuran dihitung otomatis sesuai aturan kecepatan/permintaan SNI. Konfirmasi semua nilai BELUM TERVERIFIKASI dan tinjau terhadap SNI yang berlaku sebelum digunakan._',
    RptStringKey.headingRunSchedule: 'Jadwal saluran / riser',
    RptStringKey.tblFixtureUnits: 'UBAP/DFU',
    RptStringKey.tblFlowLps: 'Aliran (L/s)',
    RptStringKey.tblVelocityMs: 'Kecepatan (m/s)',
    RptStringKey.runScheduleStackRaised: '_Tegak dinaikkan menyesuaikan cabang: {tags} — pipa tegak dibesarkan mengikuti cabang terbesar yang masuk (pipa tegak tidak pernah lebih kecil dari cabang yang diterimanya)._',
    RptStringKey.svcColdWater: 'Air dingin',
    RptStringKey.svcHotWater: 'Air panas',
    RptStringKey.svcDrainage: 'Drainase',
    RptStringKey.svcVent: 'Ven',
    RptStringKey.svcRainwater: 'Air hujan',
    RptStringKey.svcSupplyAir: 'Udara suplai',
    RptStringKey.svcReturnAir: 'Udara balik',
    RptStringKey.svcExhaust: 'Udara buang',
    RptStringKey.svcSprinkler: 'Sprinkler',
    RptStringKey.svcHydrant: 'Hidran',
    RptStringKey.elecTitle: 'Laporan perhitungan kelistrikan — {name}',
    RptStringKey.elecDate: 'Tanggal:',
    RptStringKey.elecStandard: 'Standar:',
    RptStringKey.edbSupply: 'Suplai:',
    RptStringKey.edbConnectedLoad: 'Beban terpasang:',
    RptStringKey.edbConnectedLoadValue: '**{w} W** · permintaan terdiversifikasi **{dw} W** ({kva} kVA)',
    RptStringKey.edbConnectedInclUps: ' (termasuk rugi masukan UPS)',
    RptStringKey.edbEarthingSystem: 'Sistem pembumian:',
    RptStringKey.edbOriginFault: 'Tingkat gangguan sumber:',
    RptStringKey.edbOriginFaultValue: '**{ka} kA**{ct} (dasar ketahanan hubung-singkat busbar)',
    RptStringKey.edbClearingTime: ' · waktu pemutusan **{s} s**',
    RptStringKey.edbClearingTimeKey: 'Waktu pemutusan busbar:',
    RptStringKey.edbServiceSectionKey: 'Rating pintu masuk layanan:',
    RptStringKey.edbServiceSectionValue: '**{kva} kVA per seksi** (trafo ganda, kopel normal terbuka — total {total} kVA dideklarasikan)',
    RptStringKey.edbClearingTimeValue: '**{s} s**',
    RptStringKey.edbFaultBasisExplicit: ' · _pengaturan proyek_',
    RptStringKey.edbFaultBasisEstimate: ' · _perkiraan dari ukuran sambungan yang dideklarasikan (// VERIFY)_',
    RptStringKey.edbFaultBasisDefault: ' · _bawaan — sambungan tidak dideklarasikan_',
    RptStringKey.edbFaultBasisSupplyStudy: ' · _perkiraan dari trafo yang dipilih studi pasokan untuk beban (// VERIFY)_',
    RptStringKey.edbFaultBasisGenerator: " · _perkiraan dari alternator genset (S / (sqrt3 x 400 V x Xd''), Xd'' {xd} p.u.; lembar data alternator yang berlaku) (// VERIFY)_",
    RptStringKey.edbFaultBasisInverter: ' · _perkiraan dari inverter surya ({m} x arus pengenal, dibatasi arus; lembar data inverter yang berlaku) (// VERIFY)_',
    RptStringKey.headingSupplySummary: 'Ringkasan pasokan',
    RptStringKey.ssSystem: 'Sistem:',
    RptStringKey.ssDiversifiedDemand: 'Permintaan terdiversifikasi:',
    RptStringKey.ssOriginDemand: 'Permintaan terdiversifikasi sumber:',
    RptStringKey.ssMvProtection: 'Proteksi TM trafo:',
    RptStringKey.headingPanels: 'Panel',
    RptStringKey.panelIncomer: '- Pemutus masuk: {rating} {class} {poles}P',
    RptStringKey.panelMainBusbar: '- Busbar utama: {geom}, KHA {amp} — diatur oleh {reason}',
    RptStringKey.busbarReasonWithstand: 'ketahanan hubung-singkat',
    RptStringKey.busbarReasonContinuous: 'arus kontinu',
    RptStringKey.panelWithstand: '  - Ketahanan: gangguan {fault} kA selama {dur} s, Icw {icw} kA, margin {margin} kA ({verdict})',
    RptStringKey.panelBusbarSections: '- Seksi busbar: {n} (pembagian radial, IEC 61439-1)',
    RptStringKey.panelNeutralBar: '- Bar netral: {n} mm²{oversize}, bar PE: {pe} mm²',
    RptStringKey.panelNeutralOversize: ' (×{f} pembesaran triplen)',
    RptStringKey.panelDemand: '- Permintaan: terpasang {c} W, terdiversifikasi {d} W, {a}',
    RptStringKey.panelDemandCurrentSplit: '{div} terdiversifikasi (fasa maks {undiv} tanpa diversitas)',
    RptStringKey.panelPhaseBalance: '- Keseimbangan fasa: L1 {l1} A · L2 {l2} A · L3 {l3} A (ketidakseimbangan {imb} %)',
    RptStringKey.tblWay: 'Jalur',
    RptStringKey.tblIb: 'Ib',
    RptStringKey.tblPhase: 'Fasa',
    RptStringKey.tblBreaker: 'Pemutus',
    RptStringKey.tblCable: 'Kabel',
    RptStringKey.tblLength: 'Panjang',
    RptStringKey.tblVdropCum: 'Drop V (kum)',
    RptStringKey.tblRcd: 'RCD',
    RptStringKey.headingEarthing: 'Pembumian',
    RptStringKey.eMainEarthing: 'Konduktor pembumian utama:',
    RptStringKey.eMainBonding: 'Konduktor ikatan utama:',
    RptStringKey.eElectrodeTarget: 'Target resistansi elektroda:',
    RptStringKey.headingPowerOneLine: 'Diagram daya satu-garis',
    RptStringKey.headingSourceInterlocks: 'Interlock sumber',
    RptStringKey.headingWarnings: 'Peringatan',
    RptStringKey.headingUnverifiedElec: 'Nilai belum terverifikasi',
    RptStringKey.unverifiedElecIntro: 'Nilai-nilai ini belum dikonfirmasi verbatim terhadap pasal PUIL/SNI resmi dan harus diverifikasi sebelum konstruksi:',
    RptStringKey.mepTitle: 'Laporan Layanan Bangunan MEP — {name}',
    RptStringKey.mepGenerated: '_Dibuat {date} · iSystem_',
    RptStringKey.mepUnifiedIntro: 'Laporan terpadu mekanikal · elektrikal · plambing.',
    RptStringKey.mepMechStandard: 'Standar mekanikal / plambing:',
    RptStringKey.mepElecStandard: 'Standar elektrikal:',
    RptStringKey.mepHeadingMechPlumb3: 'Mekanikal / plambing',
    RptStringKey.mepHeadingElectrical: 'Elektrikal',
    RptStringKey.mepHeadingMechPlumb1: 'Mekanikal & plambing',
    RptStringKey.headingComplianceSummary: 'Ringkasan kepatuhan',
    RptStringKey.complianceReviewed: '_Ditinjau {date} — keseluruhan: **{verdict}**_',
    RptStringKey.compliancePass: 'LULUS',
    RptStringKey.complianceReviewRequired: 'PERLU TINJAUAN',
    RptStringKey.complianceItemReview: 'TINJAU',
    RptStringKey.tblCheck: 'Pemeriksaan',
    RptStringKey.tblVerdict: 'Hasil',
    RptStringKey.tblDetail: 'Detail',
    RptStringKey.headingEquipmentSchedule: 'Jadwal peralatan',
    RptStringKey.esProjectDate: '**Proyek:** {name}  \n**Tanggal:** {date}\n\n',
    RptStringKey.esNoEquipment: '_(tidak ada peralatan dijadwalkan)_',
    RptStringKey.catPumps: 'Pompa',
    RptStringKey.catFans: 'Kipas',
    RptStringKey.catAirHandling: 'Penanganan udara (AHU / FCU / AC)',
    RptStringKey.catPanels: 'Panel listrik',
    RptStringKey.catTransformer: 'Transformator',
    RptStringKey.catGenerator: 'Genset cadangan',
    RptStringKey.catCapacitorBank: 'Bank kapasitor',
    RptStringKey.catDistributedSource: 'Baterai, PV & inverter',
    RptStringKey.catTanks: 'Tangki',
    RptStringKey.catWaterHeaters: 'Pemanas air',
    RptStringKey.esWaterHeaterService: 'Air panas ({fixtures} alat plambing)',
    RptStringKey.esWaterHeaterDuty: 'Pemulihan {recovery} L/jam, tampungan perlu {storage} L',
    RptStringKey.esWaterHeaterSize: 'Tangki {tank} L, elemen {kw} kW ({phases})',
    RptStringKey.tblTag: 'Tag',
    RptStringKey.tblDuty: 'Kapasitas',
    RptStringKey.tblModelSpec: 'Model / spesifikasi',
    RptStringKey.tblQty: 'Jml',
    RptStringKey.esClosingNote: '_Model / spesifikasi adalah tempat isian bagi insinyur untuk dilengkapi dari lembar data produsen terpilih; iSystem menentukan kapasitas, bukan model katalog._',
    RptStringKey.sysThreePhase: '3 fasa',
    RptStringKey.sysSinglePhase: '1 fasa',
    RptStringKey.esPanelService: 'Distribusi {system}',
    RptStringKey.esPanelDuty: 'Kebutuhan {kw} kW',
    RptStringKey.esPanelSize: 'Incoming {a} A',
    RptStringKey.esMotorSize: 'Motor {kw} kW',
    RptStringKey.esRoomEstimateNoDucts: 'estimasi (belum ada ducting)',
    RptStringKey.esRoomEstimateRoomOnly: 'estimasi (ruang saja)',
    RptStringKey.esAcDuty: 'Pendinginan {btu} BTU/h ({pk} PK)',
    RptStringKey.esAcSize: 'Daya masuk {kw} kW',
    RptStringKey.esTransformerService: 'Transformator distribusi',
    RptStringKey.esGeneratorService: 'Genset cadangan',
    RptStringKey.esGeneratorPrimeService: 'Genset prime',
    RptStringKey.esCapBankService: 'Bank kapasitor perbaikan faktor daya',
    RptStringKey.esBatteryService: 'Penyimpanan energi baterai',
    RptStringKey.esPvService: 'Larik PV surya',
    RptStringKey.esInverterService: 'Inverter',
    RptStringKey.esCapBankRecommendedService: 'Bank kapasitor APFC (rekomendasi)',
    RptStringKey.esCapBankApfcDuty: '{kvar} APFC, {steps} tahap{detuned}',
    RptStringKey.esCapBankDetuned: ', dengan reaktor detuning',
    RptStringKey.esAcCassette: 'AC kaset',
    RptStringKey.esAcSplitWall: 'AC split dinding',
    RptStringKey.esAcDucted: 'AC ducted',
    RptStringKey.esRoofTankService: 'Tangki atap (penampungan air)',
    RptStringKey.esGroundTankService: 'Tangki bawah (penampungan air)',
    RptStringKey.esFireBreakTankService: 'Tangki antara kebakaran (relai zona kebakaran)',
    RptStringKey.esTankCapacityUnset: 'kapasitas belum diisi',
    RptStringKey.esTankCapacityUnsetNote: '(*) Kapasitas tangki belum diisi: masukkan volume tangki untuk menyatakan kapasitasnya.',
    RptStringKey.esTankCapacityAutoNote: '(auto) = dihitung aplikasi dari kebutuhan harian; tidak diisi.',
    RptStringKey.earthNoteTnCs: 'PEN gabungan dari sumber, dipisah menjadi N dan PE terpisah di titik asal. Praktik umum PLN.',
    RptStringKey.earthNoteTnS: 'Konduktor netral dan proteksi terpisah di seluruh instalasi.',
    RptStringKey.earthNoteTt: 'Instalasi dibumikan melalui elektroda lokal; memerlukan proteksi RCD. Umum untuk lokasi mandiri/pedesaan.',
    RptStringKey.earthTailRcd: ' Impedansi lingkar gangguan tanah tinggi, sehingga RCD memberikan proteksi gangguan pada setiap sirkit akhir.',
    RptStringKey.earthTailOcpd: ' Gawai arus lebih memutus gangguan tanah; RCD tetap diperlukan untuk kotak-kontak dan lokasi khusus.',
    RptStringKey.stormRainfallValue: '**{mm} mm/jam**',
    RptStringKey.pdfPreparedBy: 'Disiapkan oleh',
    RptStringKey.pdfCheckedBy: 'Diperiksa oleh',
    RptStringKey.pdfApprovedBy: 'Disetujui oleh',
    RptStringKey.pdfPageOf: 'Halaman {x} dari {y}',
    RptStringKey.docCalcReport: 'Laporan Perhitungan MEP',
    RptStringKey.docMepReport: 'Laporan Utilitas Bangunan MEP',
    RptStringKey.docEquipSchedule: 'Jadwal Peralatan',
    RptStringKey.headingDrawings: 'Gambar',
    RptStringKey.capMechRiser: 'Diagram satu garis riser mekanikal',
    RptStringKey.capElecSld: 'Diagram satu garis kelistrikan',
    RptStringKey.untitledProject: 'Proyek tanpa judul',
    RptStringKey.feedUpfeed: 'Pompa upfeed',
    RptStringKey.feedDownfeed: 'Downfeed tangki atap',
    RptStringKey.feedBoosterNoTank: 'Pompa booster (tanpa tangki atap)',
    RptStringKey.feedDirectMains: 'Langsung dari pipa induk',
    RptStringKey.esSvcDomesticWater: 'Suplai air bersih',
    RptStringKey.esSvcFireStandpipe: 'Pompa hidran kebakaran',
    RptStringKey.esSvcMechVent: 'Ventilasi mekanis',
    RptStringKey.esSvcExhaustVent: 'Ventilasi udara buang',
    RptStringKey.esSvcTransferPump: 'Pompa transfer (tangki bawah ke tangki atap)',
    RptStringKey.esSvcSewageEjector: 'Pompa ejektor air kotor (bak ke saluran gedung)',
    RptStringKey.esSvcSewageEjectorStandby: 'Pompa ejektor air kotor (cadangan)',
    RptStringKey.esSvcHwRecirc: 'Resirkulasi air panas',
    RptStringKey.esSvcDomesticWaterStandby: 'Suplai air bersih (cadangan)',
    RptStringKey.esSvcTransferPumpStandby: 'Pompa transfer (cadangan)',
    RptStringKey.esSvcHwRecircStandby: 'Resirkulasi air panas (cadangan)',
    RptStringKey.warnLeadIn: '[{code}] (pesan dalam bahasa Inggris) ',
    RptStringKey.lkGeneral: 'umum',
    RptStringKey.lkLighting: 'penerangan',
    RptStringKey.lkSocket: 'kotak-kontak',
    RptStringKey.lkHeating: 'pemanas',
    RptStringKey.lkHvac: 'tata udara',
    RptStringKey.lkMotor: 'motor',
    RptStringKey.lkPump: 'pompa',
    RptStringKey.lkEvCharger: 'pengisi daya EV',
    RptStringKey.lkWelding: 'las',
    RptStringKey.lkCapacitor: 'kapasitor',
    RptStringKey.lkUps: 'UPS',
    RptStringKey.lkSpare: 'cadangan',
    RptStringKey.lkFeeder: 'pengumpan',
    RptStringKey.pnUtility: 'utilitas',
    RptStringKey.pnGenerator: 'genset',
    RptStringKey.pnAts: 'ATS',
    RptStringKey.pnCos: 'COS',
    RptStringKey.olMainLvBus: 'Busbar utama TR',
    RptStringKey.olMainPanel: 'Panel utama',
    RptStringKey.olPlnUtility: 'Utilitas PLN',
    RptStringKey.olGenerator: 'Genset',
    RptStringKey.olEssentialBus: 'Busbar esensial',
    RptStringKey.olHybridInverter: 'Inverter hibrida',
    RptStringKey.olSolarArray: 'Larik PV',
    RptStringKey.olBattery: 'Baterai',
    RptStringKey.olPvInverter: 'Inverter PV',
    RptStringKey.olBatteryInverter: 'Inverter baterai',
    RptStringKey.olUpsCriticalBus: 'UPS / busbar kritis',
    RptStringKey.olManualChangeover: 'pemindah manual',
    RptStringKey.olTransferSwitch: 'saklar pemindah',
    RptStringKey.olVoltsLv: '{v} V TR',
    RptStringKey.olNoteLead: '(catatan dalam bahasa Inggris) ',
    RptStringKey.esSvcFireSprinkler: 'Pompa sprinkler kebakaran',
    RptStringKey.esSvcFireStandbyPump: 'Pompa kebakaran (cadangan)',
    RptStringKey.esSvcFireJockeyPump: 'Pompa jockey kebakaran',
    RptStringKey.esSvcFireTransferPump: 'Pompa transfer tangki kebakaran',
    RptStringKey.dbDrainageSlope: 'Kemiringan desain drainase:',
    RptStringKey.dbDrainageSlopeValue: '**1:{n}** (Manning n {manning}, pengisian desain {fill})',
    RptStringKey.pnPv: 'larik PV',
    RptStringKey.pnPvInverter: 'inverter PV',
    RptStringKey.pnBattery: 'baterai',
    RptStringKey.pnBatteryInverter: 'inverter baterai',
    RptStringKey.pnHybridInverter: 'inverter hibrida',
    RptStringKey.pnBus: 'bus',
    RptStringKey.pnMainPanel: 'panel utama',
    RptStringKey.pnTransformer: 'transformator',
    RptStringKey.pnCapacitor: 'bank kapasitor',
    RptStringKey.ilMechanical: 'mekanis',
    RptStringKey.ilElectrical: 'elektrik',
    RptStringKey.hazLight: 'Bahaya Kebakaran Ringan',
    RptStringKey.hazOh1: 'Bahaya Kebakaran Sedang Kelompok I',
    RptStringKey.hazOh2: 'Bahaya Kebakaran Sedang Kelompok II',
    RptStringKey.hazExtra: 'Bahaya Kebakaran Berat',
    RptStringKey.fitElbow: 'belokan',
    RptStringKey.fitTee: 'tee',
    RptStringKey.fitCross: 'silang',
    RptStringKey.fitReducer: 'reduser',
    RptStringKey.mqTitle: '# Penawaran MEP — {project}',
    RptStringKey.mqMechBom: '## Daftar material mekanis',
    RptStringKey.mqElecBom: '## Daftar material elektrik',
    RptStringKey.mqMechHead: '| Jml | Satuan | Item | Harga satuan ({cur}) | Jumlah ({cur}) |',
    RptStringKey.mqElecHead: '| Jml | Kategori | Uraian | SKU | Harga satuan ({cur}) | Jumlah ({cur}) |',
    RptStringKey.mqUnpriced: '(belum berharga)',
    RptStringKey.mqQuotation: '## Penawaran harga',
    RptStringKey.mqQuoteHead: '| Item | Jumlah ({cur}) |',
    RptStringKey.mqMechMaterial: 'Material mekanis',
    RptStringKey.mqElecMaterial: 'Material elektrik',
    RptStringKey.mqMaterialSubtotal: 'Subtotal material',
    RptStringKey.mqLabour: 'Upah kerja ({h} jam)',
    RptStringKey.mqOverhead: 'Biaya umum',
    RptStringKey.mqContingency: 'Biaya tak terduga',
    RptStringKey.mqMargin: 'Margin',
    RptStringKey.mqGrandTotal: 'Total keseluruhan',
    RptStringKey.mqUnmeasuredNote: '> {n} baris mekanis memuat jalur pada lembar yang belum dikalibrasi (terukur 0 m): panjang, material dan upahnya masih terlalu rendah sampai lembar dikalibrasi.',
    RptStringKey.mqUnpricedNote: '> {n} baris belum berharga (tidak ada harga di daftar harga) dan tidak termasuk dalam subtotal material ({mech} mekanis, {elec} elektrik).',
    RptStringKey.mqAssumedNote: "> {n} baris mekanis adalah asumsi perhitungan yang tidak tergambar (bertanda 'assumed'): pastikan sebelum pemesanan.",
    RptStringKey.mqEquipmentNote: '> {n} item peralatan terjadwal (pompa, tangki, unit udara, kipas, unit AC) dicantumkan menurut kapasitas dan diberi harga per unit; item yang belum berharga tidak termasuk dalam subtotal.',
    RptStringKey.sevError: 'GALAT',
    RptStringKey.sevWarn: 'PERINGATAN',
    RptStringKey.sevInfo: 'INFO',
    RptStringKey.phaseCell3ph: '3 fasa',
    RptStringKey.olGenStandby: 'Siaga',
    RptStringKey.olGenSizing: 'Ukuran genset: {kva} kVA, ditentukan oleh {reason} (beban jalan {run} kVA, start motor {start} kVA{ads})',
    RptStringKey.olGenStepLoad: 'Beban langkah genset saat transfer: {step} kW sekaligus vs langkah pertama yang diizinkan {allow} kW ({pct} % dari {rated} kW pengenal) — {verdict}',
    RptStringKey.olGenStepLoadOk: 'OK',
    RptStringKey.olGenStepLoadStaged: 'melebihi: ambil beban bertahap (grup pelepasan beban, starter bertunda)',
    RptStringKey.olGenSizingRunning: 'beban jalan',
    RptStringKey.olGenSizingMotorStart: 'start motor',
    RptStringKey.olGenSizingDisconnection: 'pemutusan otomatis (ADS pada arus gangguan alternator)',
    RptStringKey.olGenPrime: 'Utama (kontinu)',
    RptStringKey.fireSystemPumpKey: '{tag} — kurva rating pompa {system} (NFPA 20):',
    RptStringKey.fireSystemSprinkler: 'sprinkler',
    RptStringKey.fireSystemStandpipe: 'hidran',
    RptStringKey.fireSystemTransfer: 'transfer tangki',
    RptStringKey.fireGravityKey: 'Suplai kebakaran gravitasi ({system}, tanpa pompa):',
    RptStringKey.fireGravityValue: '{lps} L/s · head tersedia {avail} m vs dibutuhkan {need} m · {verdict}',
    RptStringKey.fireGravityOk: 'OK',
    RptStringKey.fireGravityShort: 'KURANG - tambahkan pompa kebakaran',
    RptStringKey.fireDryKey: 'Suplai kebakaran kering ({system}, dipasok mobil pemadam):',
    RptStringKey.fireDryValue: '{lps} L/s · {m} m ({kpa} kPa) dibutuhkan di sambungan pemadam kebakaran (FDC)',
    RptStringKey.headingDocumentControl: 'Kontrol dokumen',
    RptStringKey.dcProjectAddress: 'Alamat proyek:',
    RptStringKey.dcOwner: 'Pemilik:',
    RptStringKey.dcClient: 'Klien:',
    RptStringKey.dcConsultant: 'Konsultan:',
    RptStringKey.dcDocNumber: 'Nomor dokumen:',
    RptStringKey.dcRevisionTag: 'Revisi:',
    RptStringKey.dcIssueStatus: 'Status penerbitan:',
    RptStringKey.dcPreparedBy: 'Disiapkan oleh:',
    RptStringKey.dcCheckedBy: 'Diperiksa oleh:',
    RptStringKey.dcApprovedBy: 'Disetujui oleh:',
    RptStringKey.headingRoomAirCooling: 'Udara ruang & beban pendinginan',
    RptStringKey.tblRoom: 'Ruang',
    RptStringKey.tblAreaM2: 'Luas (m2)',
    RptStringKey.tblAch: 'ACH',
    RptStringKey.tblAirflowLps: 'Aliran udara (L/s)',
    RptStringKey.tblCoolingKw: 'Pendinginan (kW)',
    RptStringKey.tblCoolingPk: 'Unit (PK)',
    RptStringKey.tblEquipmentDuty: 'Kapasitas peralatan',
    RptStringKey.headingDrainageVentStorm: 'Drainase, ven & air hujan',
    RptStringKey.headingUnverifiedStandards: 'Standar Belum Terverifikasi (// VERIFY)',
    RptStringKey.unverifiedStandardsIntro: 'Parameter rekayasa berikut membawa penanda kejujuran // VERIFY dalam SniProfile, SniVentilationProfile, dan PuilProfile serta harus dikonfirmasi terhadap naskah pasal resmi sebelum pengajuan perizinan:',
    RptStringKey.tblDiscipline: 'Profil / Standar',
    RptStringKey.tblCitation: 'Kutipan / Pasal',
    RptStringKey.tblStatus: 'Tingkat Verifikasi',
    RptStringKey.tblVerifyNote: 'Catatan Rekayasa (// VERIFY)',
    RptStringKey.headingDesignIssuesAck: 'Masalah Desain & Persetujuan (IssueAck)',
    RptStringKey.issuesNone: 'Tidak ada masalah desain terbuka atau catatan yang belum disetujui.',
    RptStringKey.tblSeverity: 'Tingkat',
    RptStringKey.tblIssueCode: 'Masalah / Aturan',
    RptStringKey.tblElement: 'Lokasi',
    RptStringKey.tblAckStatus: 'Status',
    RptStringKey.tblAuthorDate: 'Disetujui Oleh',
    RptStringKey.tblAckNote: 'Catatan Insinyur',
    RptStringKey.ackStatusAcknowledged: 'DISETUJUI',
    RptStringKey.ackStatusOpen: 'TERBUKA',
}
kReportStringsId = k_report_strings_id

_BILINGUAL_DUAL_PREFIXES: tuple[str, ...] = (
    "heading",
    "tbl",
    "cat",
    "svc",
    "verdict",
    "compliance",
    "doc",
    "ackStatus",
)

_BILINGUAL_DUAL_KEYS: frozenset[RptStringKey] = frozenset(
    {
        RptStringKey.calcTitle,
        RptStringKey.elecTitle,
        RptStringKey.mepTitle,
        RptStringKey.mepUnifiedIntro,
        RptStringKey.mepHeadingMechPlumb1,
        RptStringKey.mepHeadingMechPlumb3,
        RptStringKey.mepHeadingElectrical,
        RptStringKey.unverifiedIntro,
        RptStringKey.unverifiedElecIntro,
        RptStringKey.unverifiedStandardsIntro,
        RptStringKey.unverifiedAllVerified,
        RptStringKey.calcClosingNote,
        RptStringKey.issuesNone,
        RptStringKey.feedUpfeed,
        RptStringKey.feedDownfeed,
        RptStringKey.feedBoosterNoTank,
        RptStringKey.feedDirectMains,
    }
)


def _join_bilingual(id_text: str, en_text: str, key: RptStringKey) -> str:
    if id_text.strip().lower() == en_text.strip().lower():
        return en_text
    # Key labels ending with ':' -> 'Lantai / Levels:'
    if id_text.endswith(":") and en_text.endswith(":") and "{" not in en_text:
        return f"{id_text[:-1]} / {en_text[:-1]}:"
    if key in (
        RptStringKey.unverifiedIntro,
        RptStringKey.unverifiedElecIntro,
        RptStringKey.unverifiedStandardsIntro,
        RptStringKey.mepUnifiedIntro,
    ):
        return f"{id_text} / {en_text}"
    if key == RptStringKey.calcClosingNote:
        id_clean = id_text.strip("_")
        en_clean = en_text.strip("_")
        return f"_{id_clean} / {en_clean}_"
    return f"{id_text} / {en_text}"


class ReportStrings:
    """Resolves RptStringKey against ReportLocale (en, id, or bilingual)."""

    def __init__(self, locale: ReportLocale | str = ReportLocale.en) -> None:
        self.locale: ReportLocale = ReportLocale.parse(locale)

    @classmethod
    def en(cls) -> ReportStrings:
        return cls(ReportLocale.en)

    @classmethod
    def id(cls) -> ReportStrings:
        return cls(ReportLocale.id)

    @classmethod
    def bilingual(cls) -> ReportStrings:
        return cls(ReportLocale.bilingual)

    @classmethod
    def for_drawing(cls, language: DrawingLanguage | str) -> ReportStrings:
        parsed = ReportLocale.parse(language)
        if parsed == ReportLocale.en:
            return cls.en()
        return cls.id()

    forDrawing = for_drawing

    def _should_dual(self, key: RptStringKey, en_val: str, id_val: str) -> bool:
        if key in _BILINGUAL_DUAL_KEYS:
            return True
        kname = key.value
        if any(kname.startswith(p) for p in _BILINGUAL_DUAL_PREFIXES):
            return True
        if id_val.endswith(":") and en_val.endswith(":") and "{" not in en_val:
            return True
        return False

    def __call__(self, key: RptStringKey) -> str:
        en_val = k_report_strings_en[key]
        if self.locale == ReportLocale.en:
            return en_val
        id_val = k_report_strings_id.get(key, en_val)
        if self.locale == ReportLocale.id:
            return id_val
        # Bilingual: headings, table headers, key labels, and core intros print 'ID / EN';
        # dense numerical templates print Indonesian with English fallback clarity.
        if self._should_dual(key, en_val, id_val):
            return _join_bilingual(id_val, en_val, key)
        return f"{id_val} / {en_val}" if ("{" not in en_val and len(en_val) <= 40 and id_val != en_val) else id_val

    call = __call__

    def format(self, key: RptStringKey, params: Mapping[str, Any]) -> str:
        en_tmpl = k_report_strings_en[key]
        id_tmpl = k_report_strings_id.get(key, en_tmpl)

        def sub(tmpl: str) -> str:
            out = tmpl
            for k, v in params.items():
                out = out.replace(f"{{{k}}}", str(v))
            return out

        if self.locale == ReportLocale.en:
            return sub(en_tmpl)
        if self.locale == ReportLocale.id:
            return sub(id_tmpl)
        # Bilingual
        en_s = sub(en_tmpl)
        id_s = sub(id_tmpl)
        if self._should_dual(key, en_tmpl, id_tmpl):
            return _join_bilingual(id_s, en_s, key)
        # Bullet line starting with '- ': keep single bullet with ID + EN
        if id_s.startswith("- ") and en_s.startswith("- ") and id_s != en_s:
            return f"{id_s} / {en_s[2:]}"
        return id_s


_LOAD_KIND_KEYS: dict[str, RptStringKey] = {
    "general": RptStringKey.lkGeneral,
    "lighting": RptStringKey.lkLighting,
    "socket": RptStringKey.lkSocket,
    "heating": RptStringKey.lkHeating,
    "hvac": RptStringKey.lkHvac,
    "motor": RptStringKey.lkMotor,
    "pump": RptStringKey.lkPump,
    "evCharger": RptStringKey.lkEvCharger,
    "welding": RptStringKey.lkWelding,
    "capacitor": RptStringKey.lkCapacitor,
    "ups": RptStringKey.lkUps,
    "spare": RptStringKey.lkSpare,
    "feeder": RptStringKey.lkFeeder,
}


def load_kind_label(k: Any, s: ReportStrings) -> str:
    raw = getattr(k, "value", getattr(k, "name", str(k)))
    key = _LOAD_KIND_KEYS.get(str(raw))
    return s(key) if key is not None else str(raw)


_POWER_NODE_KIND_KEYS: dict[str, RptStringKey] = {
    "utility": RptStringKey.pnUtility,
    "generator": RptStringKey.pnGenerator,
    "ats": RptStringKey.pnAts,
    "pv": RptStringKey.pnPv,
    "pvInverter": RptStringKey.pnPvInverter,
    "battery": RptStringKey.pnBattery,
    "batteryInverter": RptStringKey.pnBatteryInverter,
    "hybridInverter": RptStringKey.pnHybridInverter,
    "bus": RptStringKey.pnBus,
    "mainPanel": RptStringKey.pnMainPanel,
    "transformer": RptStringKey.pnTransformer,
    "capacitor": RptStringKey.pnCapacitor,
}


def power_node_kind_label(k: Any, s: ReportStrings) -> str:
    raw = getattr(k, "value", getattr(k, "name", str(k)))
    key = _POWER_NODE_KIND_KEYS.get(str(raw))
    return s(key) if key is not None else str(raw)


def interlock_kind_label(k: Any, s: ReportStrings) -> str:
    raw = str(getattr(k, "value", getattr(k, "name", str(k))))
    if raw == "mechanical":
        return s(RptStringKey.ilMechanical)
    if raw == "electrical":
        return s(RptStringKey.ilElectrical)
    return raw


def fire_hazard_label(h: FireHazardClass | str, s: ReportStrings) -> str:
    raw = str(getattr(h, "value", getattr(h, "name", str(h))))
    mapping = {
        "lightHazard": RptStringKey.hazLight,
        "ordinaryHazard1": RptStringKey.hazOh1,
        "ordinaryHazard2": RptStringKey.hazOh2,
        "extraHazard": RptStringKey.hazExtra,
    }
    key = mapping.get(raw)
    return s(key) if key is not None else raw


def fitting_type_label(t: FittingType | str, s: ReportStrings) -> str:
    raw = str(getattr(t, "value", getattr(t, "name", str(t))))
    mapping = {
        "elbow": RptStringKey.fitElbow,
        "tee": RptStringKey.fitTee,
        "cross": RptStringKey.fitCross,
        "reducer": RptStringKey.fitReducer,
    }
    key = mapping.get(raw)
    return s(key) if key is not None else raw


def ac_unit_kind_label(c: NodeComponent, s: ReportStrings) -> str:
    if c == NodeComponent.acCassette:
        return s(RptStringKey.esAcCassette)
    if c == NodeComponent.acSplitWall:
        return s(RptStringKey.esAcSplitWall)
    if c == NodeComponent.acDucted:
        return s(RptStringKey.esAcDucted)
    return getattr(c, "label", c.value)


k_power_one_line_label_keys: dict[str, RptStringKey] = {
    "Main LV bus": RptStringKey.olMainLvBus,
    "Main panel": RptStringKey.olMainPanel,
    "PLN utility": RptStringKey.olPlnUtility,
    "Generator": RptStringKey.olGenerator,
    "Essential bus": RptStringKey.olEssentialBus,
    "Hybrid inverter": RptStringKey.olHybridInverter,
    "Solar array": RptStringKey.olSolarArray,
    "Battery": RptStringKey.olBattery,
    "PV inverter": RptStringKey.olPvInverter,
    "Battery inverter": RptStringKey.olBatteryInverter,
    "UPS / critical bus": RptStringKey.olUpsCriticalBus,
}
kPowerOneLineLabelKeys = k_power_one_line_label_keys


def power_one_line_label_key(label: str) -> RptStringKey | None:
    return k_power_one_line_label_keys.get(label)


def power_one_line_label_text(label: str, strings: ReportStrings) -> str:
    key = power_one_line_label_key(label)
    return label if key is None else strings(key)


_VOLTS_LV_RE = re.compile(r"^([0-9.,]+) V LV$")


def power_one_line_sub_text(sub: str, strings: ReportStrings) -> str:
    if sub == "manual changeover":
        return strings(RptStringKey.olManualChangeover)
    if sub == "transfer switch":
        return strings(RptStringKey.olTransferSwitch)
    for word, key in (
        (" kVA Prime (continuous)", RptStringKey.olGenPrime),
        (" kVA Standby", RptStringKey.olGenStandby),
    ):
        idx = sub.find(word)
        if idx >= 0:
            return f"{sub[:idx]} kVA {strings(key)}{sub[idx + len(word):]}"
    m = _VOLTS_LV_RE.match(sub)
    if m is not None:
        return strings.format(RptStringKey.olVoltsLv, {"v": m.group(1)})
    return sub


export_camel_aliases(globals())
