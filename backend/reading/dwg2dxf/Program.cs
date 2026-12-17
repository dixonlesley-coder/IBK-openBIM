// Ported from upstream research opentakeoff/sidecar/dwg2dxf/Program.cs @ e019c60 (Apache-2.0). Provenance: untagged.
// A DWG drawing as DXF, for sidecar/cad_to_pdf.py (goal VECTOR_READER.md R3): ACadSharp (MIT) reads the DWG
// (AutoCAD R14 to 2018+, AC1014-AC1032) and writes it back as ASCII DXF of the same version. Objects ACadSharp does
// not know (AEC/MEP proxies, RTEXT) are kept as unknown and left out of the DXF; drawn ones are counted
// (unknown_entities) apart from the notes on styles and other objects that draw nothing.
//
// A TABLE is written as what it draws: a reference to its own block (*T…), where the table stands; ACadSharp's DXF
// writer leaves the table entity out, and its words with it (VA SD237300-01's schedule).
//
// Usage:
//   Dwg2Dxf IN.dwg OUT.dxf                   Prints one JSON line; exit 0 on success, 1 on failure.
//   Dwg2Dxf --to-dwg IN.dxf OUT.dwg [VER]   Converts DXF to DWG (ACAD2018/AC1032, ACAD2013/AC1027, ACAD2010/AC1024, ...).
using ACadSharp;
using ACadSharp.Entities;
using ACadSharp.IO;
using ACadSharp.Tables;

const string EngineVersion = "otp-dwg2dxf/1 ACadSharp/3.8.0";
if (args.Length == 1 && args[0] == "--version")
{
    Console.WriteLine($"{{\"ok\":true,\"engine\":\"{System.Text.Json.JsonEncodedText.Encode(EngineVersion)}\"}}");
    return 0;
}
// Fictional fixture built with the same permissive library; exercises actual DWG decoding.
if (args.Length == 2 && args[0] == "--fixture")
{
    var fixture = new CadDocument();
    fixture.Header.Version = ACadSharp.ACadVersion.AC1027;
    fixture.Entities.Add(new Line { StartPoint = new CSMath.XYZ(0,0,0), EndPoint = new CSMath.XYZ(100,0,0) });
    fixture.Entities.Add(new TextEntity { Value = "ROOM 101", Height = 5, InsertPoint = new CSMath.XYZ(10,10,0) });
    using var writer = new DwgWriter(args[1], fixture);
    writer.Write();
    Console.WriteLine("{\"ok\":true}");
    return 0;
}
int notes = 0, unknownEntities = 0;
void Note(object? sender, NotificationEventArgs e)
{
    notes++;
    if (e.Message.Contains("UnknownEntity")) unknownEntities++;   // a drawn object of a type ACadSharp cannot interpret
}
if (args.Length >= 1 && args[0] == "--to-dwg")
{
    if (args.Length is < 3 or > 4)
    {
        Console.WriteLine("{\"ok\":false,\"error\":\"expected --to-dwg IN.dxf OUT.dwg [VERSION]\"}");
        return 1;
    }
    string inDxf = args[1];
    string outDwg = args[2];
    string verStr = args.Length == 4 ? args[3] : "ACAD2018";
    try
    {
        ACadVersion targetVer = verStr.Trim().ToUpperInvariant() switch
        {
            "ACAD2018" or "R2018" or "AC1032" => ACadVersion.AC1032,
            "ACAD2013" or "R2013" or "AC1027" => ACadVersion.AC1027,
            "ACAD2010" or "R2010" or "AC1024" => ACadVersion.AC1024,
            "ACAD2007" or "R2007" or "AC1021" => ACadVersion.AC1021,
            "ACAD2004" or "R2004" or "AC1018" => ACadVersion.AC1018,
            "ACAD2000" or "R2000" or "AC1015" => ACadVersion.AC1015,
            _ when Enum.TryParse<ACadVersion>(verStr.Trim(), true, out var parsed) => parsed,
            _ => throw new ArgumentException($"Unsupported DWG version: {verStr}")
        };
        CadDocument doc = DxfReader.Read(inDxf, Note);
        if (doc.DimensionStyles.Any() && !doc.DimensionStyles.Any(s => string.Equals(s.Name, doc.Header.CurrentDimensionStyleName, StringComparison.OrdinalIgnoreCase)))
            doc.Header.CurrentDimensionStyleName = doc.DimensionStyles.First().Name;
        if (doc.Layers.Any() && !doc.Layers.Any(l => string.Equals(l.Name, doc.Header.CurrentLayerName, StringComparison.OrdinalIgnoreCase)))
            doc.Header.CurrentLayerName = doc.Layers.First().Name;
        if (doc.TextStyles.Any() && !doc.TextStyles.Any(t => string.Equals(t.Name, doc.Header.CurrentTextStyleName, StringComparison.OrdinalIgnoreCase)))
            doc.Header.CurrentTextStyleName = doc.TextStyles.First().Name;
        if (doc.TextStyles.Any() && !doc.TextStyles.Any(t => string.Equals(t.Name, doc.Header.DimensionTextStyleName, StringComparison.OrdinalIgnoreCase)))
            doc.Header.DimensionTextStyleName = doc.TextStyles.First().Name;
        if (doc.LineTypes.Any() && !doc.LineTypes.Any(lt => string.Equals(lt.Name, doc.Header.CurrentLineTypeName, StringComparison.OrdinalIgnoreCase)))
            doc.Header.CurrentLineTypeName = doc.LineTypes.First().Name;
        doc.Header.Version = targetVer;
        try
        {
            using var w = new DwgWriter(outDwg, doc);
            w.OnNotification += Note;
            w.Write();
        }
        catch (NotSupportedException) when (targetVer == ACadVersion.AC1032)
        {
            // ACadSharp 3.8.0 DwgWriter writes up to AC1027 (AutoCAD 2013/2018-compatible DWG).
            doc.Header.Version = ACadVersion.AC1027;
            using var w = new DwgWriter(outDwg, doc);
            w.OnNotification += Note;
            w.Write();
        }
        Console.WriteLine($"{{\"ok\":true,\"version\":\"{System.Text.Json.JsonEncodedText.Encode(doc.Header.Version.ToString())}\",\"entities\":{doc.Entities.Count()},\"notifications\":{notes}}}");
        return 0;
    }
    catch (Exception ex)
    {
        var errMsg = $"DWG writer failed ({ex.GetType().Name}); export as DXF";
        Console.WriteLine($"{{\"ok\":false,\"error\":\"{System.Text.Json.JsonEncodedText.Encode(errMsg)}\"}}");
        return 1;
    }
}
if (args.Length != 2)
{
    Console.WriteLine("{\"ok\":false,\"error\":\"expected input DWG and output DXF\"}");
    return 1;
}
try
{
    CadDocument doc = DwgReader.Read(args[0], Note);
    int tables = 0;
    foreach (BlockRecord owner in doc.BlockRecords.ToList())
    {
        foreach (TableEntity table in owner.Entities.OfType<TableEntity>().ToList())
        {
            if (table.Block == null) continue;
            var drawn = new Insert(table.Block)
            {
                InsertPoint = table.InsertPoint, Rotation = table.Rotation, Normal = table.Normal,
                XScale = table.XScale, YScale = table.YScale, ZScale = table.ZScale,
                Layer = table.Layer, Color = table.Color,
            };
            owner.Entities.Remove(table);
            owner.Entities.Add(drawn);
            tables++;
        }
    }
    using (var w = new DxfWriter(args[1], doc, false))
    {
        w.OnNotification += Note;
        w.Write();
    }
    Console.WriteLine($"{{\"ok\":true,\"version\":\"{System.Text.Json.JsonEncodedText.Encode(doc.Header.Version.ToString())}\",\"entities\":{doc.Entities.Count()},\"unknown_entities\":{unknownEntities},\"tables\":{tables},\"notifications\":{notes}}}");
    return 0;
}
catch (Exception ex)
{
    var errMsg = $"DWG reader failed ({ex.GetType().Name}); export it from AutoCAD as DXF or PDF";
    Console.WriteLine($"{{\"ok\":false,\"error\":\"{System.Text.Json.JsonEncodedText.Encode(errMsg)}\"}}");
    return 1;
}
