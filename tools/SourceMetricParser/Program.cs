using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using Microsoft.CodeAnalysis;
using Microsoft.CodeAnalysis.CSharp;
using Microsoft.CodeAnalysis.CSharp.Syntax;
using Microsoft.CodeAnalysis.Text;

using var request = JsonDocument.Parse(Console.In.ReadToEnd());
var input = request.RootElement;
if (!LanguageVersionFacts.TryParse(input.GetProperty("language_version").GetString(), out var language))
    throw new ArgumentException("Unknown C# language version.");
var defines = input.GetProperty("defines").EnumerateArray().Select(x => x.GetString()!).ToArray();
var options = new CSharpParseOptions(language, preprocessorSymbols: defines);
var files = new List<object>();
foreach (var entry in input.GetProperty("sources").EnumerateObject())
{
    var source = entry.Value.GetString()!;
    var tree = CSharpSyntaxTree.ParseText(source, options, entry.Name, Encoding.UTF8);
    var root = tree.GetRoot();
    int[] Bytes(TextSpan span) => [
        Encoding.UTF8.GetByteCount(source.AsSpan(0, span.Start)),
        Encoding.UTF8.GetByteCount(source.AsSpan(0, span.End))
    ];
    var comments = new List<int[]>();
    var inactive = new List<int[]>();
    foreach (var trivia in root.DescendantTrivia(descendIntoTrivia: true))
    {
        if (trivia.IsKind(SyntaxKind.SingleLineCommentTrivia)
            || trivia.IsKind(SyntaxKind.MultiLineCommentTrivia)
            || trivia.IsKind(SyntaxKind.SingleLineDocumentationCommentTrivia)
            || trivia.IsKind(SyntaxKind.MultiLineDocumentationCommentTrivia))
            comments.Add(Bytes(trivia.FullSpan));
        if (trivia.IsKind(SyntaxKind.DisabledTextTrivia) || trivia.IsDirective)
            inactive.Add(Bytes(trivia.FullSpan));
    }
    files.Add(new {
        path = entry.Name,
        comments,
        inactive,
        callables = root.DescendantNodes()
            .Where(node => IsCallable(node) && !node.Ancestors().Any(IsCallable))
            .Select(node => Bytes(node.Span)).ToArray(),
        diagnostics = tree.GetDiagnostics()
            .Where(x => x.Severity == DiagnosticSeverity.Error)
            .Select(x => new {
                id = x.Id, message = x.GetMessage(),
                line = x.Location.GetLineSpan().StartLinePosition.Line + 1,
                column = x.Location.GetLineSpan().StartLinePosition.Character + 1
            }).ToArray()
    });
}
var assembly = typeof(CSharpSyntaxTree).Assembly;
Console.Write(JsonSerializer.Serialize(new {
    instrument = new {
        name = "Microsoft.CodeAnalysis.CSharp",
        version = assembly.GetName().Version!.ToString(),
        sha256 = Convert.ToHexString(SHA256.HashData(File.ReadAllBytes(assembly.Location))).ToLowerInvariant(),
        language_version = language.ToString(),
        defines
    },
    files
}));

static bool IsCallable(SyntaxNode node) => node switch
{
    BaseMethodDeclarationSyntax method => method.Body is not null || method.ExpressionBody is not null,
    AccessorDeclarationSyntax accessor => accessor.Body is not null || accessor.ExpressionBody is not null,
    LocalFunctionStatementSyntax local => local.Body is not null || local.ExpressionBody is not null,
    _ => false
};
