using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using Microsoft.CodeAnalysis;
using Microsoft.CodeAnalysis.CSharp;
using Microsoft.CodeAnalysis.CSharp.Syntax;
using Microsoft.CodeAnalysis.Operations;
using Microsoft.CodeAnalysis.Diagnostics;
using System.Reflection;
using System.Runtime.Loader;
using Microsoft.CodeAnalysis.MSBuild;
using Microsoft.CodeAnalysis.Text;

using var request = JsonDocument.Parse(Console.In.ReadToEnd());
var input = request.RootElement;
var sources = input.GetProperty("sources").EnumerateObject()
    .ToDictionary(x => x.Name, x => x.Value.GetString()!);
var retained = input.GetProperty("retained_files").EnumerateArray()
    .Select(x => x.GetString()!).ToHashSet();
if (!retained.IsSubsetOf(sources.Keys))
    throw new ArgumentException("Retained files must belong to the source inventory.");
var definitions = input.GetProperty("projects").EnumerateArray()
    .ToDictionary(x => x.GetProperty("id").GetString()!, x => x.Clone());
var compilations = new Dictionary<string, CSharpCompilation>();
var trees = new Dictionary<string, SyntaxTree[]>();
var treeProjects = new Dictionary<SyntaxTree, string>();
var logicalProjects = new Dictionary<string, string>();
var visiting = new HashSet<string>();
var gaps = new List<object>();
var diagnostics = new List<object>();
var generatedSources = new List<object>();
var compilerContexts = new List<object>();
var methods = new Dictionary<IMethodSymbol, string>(SymbolEqualityComparer.Default);
var units = new Dictionary<string, object>();
var contextUnitIds = new HashSet<(string Project, string Id)>();
var bodies = new List<(string Project, SyntaxNode Node, string Id)>();
var fieldUsers = new Dictionary<string, HashSet<string>>();
var fileFieldUsers = new Dictionary<string, HashSet<string>>();
var dependencies = new HashSet<(string Source, string Target)>();
var fileDependencies = new HashSet<(string Source, string Target)>();
var analyzed = new HashSet<string>();
var fileModules = new Dictionary<string, HashSet<string>>();
var workspaceMode = input.TryGetProperty("workspace_mode", out var workspaceFlag) && workspaceFlag.GetBoolean();
var workspaceRoot = workspaceMode ? input.GetProperty("workspace_root").GetString()! : "";

string CanonicalPath(string path) => workspaceMode && Path.IsPathRooted(path)
    ? Path.GetRelativePath(workspaceRoot, path).Replace('\\', '/') : path.Replace('\\', '/');

string ProjectName(string id) => logicalProjects.GetValueOrDefault(id, id);

CSharpCompilation Build(string id)
{
    if (compilations.TryGetValue(id, out var saved)) return saved;
    if (!visiting.Add(id))
        throw new ArgumentException($"Cyclic compiler project references: {id}");
    var project = definitions[id];
    if (!LanguageVersionFacts.TryParse(project.GetProperty("language_version").GetString(), out var language))
        throw new ArgumentException($"Unknown C# language version for {id}.");
    var options = new CSharpParseOptions(language, preprocessorSymbols:
        project.GetProperty("defines").EnumerateArray().Select(x => x.GetString()!));
    var syntax = project.GetProperty("files").EnumerateArray()
        .Select(x => x.GetString()!).Select(path =>
            CSharpSyntaxTree.ParseText(sources[path], options, path, Encoding.UTF8)).ToArray();
    var references = project.GetProperty("references").EnumerateArray()
        .Select(x => (MetadataReference)MetadataReference.CreateFromFile(x.GetString()!)).ToList();
    foreach (var reference in project.GetProperty("project_references").EnumerateArray())
        references.Add(Build(reference.GetString()!).ToMetadataReference());
    var compilationOptions = new CSharpCompilationOptions(
        OutputKind.DynamicallyLinkedLibrary, allowUnsafe: true,
        nullableContextOptions: NullableContextOptions.Enable);
    if (project.TryGetProperty("key_file", out var key) && key.ValueKind == JsonValueKind.String)
        compilationOptions = compilationOptions.WithCryptoKeyFile(key.GetString())
            .WithStrongNameProvider(new DesktopStrongNameProvider())
            .WithPublicSign(project.GetProperty("public_sign").GetBoolean())
            .WithDelaySign(project.GetProperty("delay_sign").GetBoolean());
    var compilation = CSharpCompilation.Create(
        project.GetProperty("assembly_name").GetString(), syntax, references, compilationOptions);
    if (project.TryGetProperty("analyzers", out var analyzerPaths))
    {
        var loader = new GeneratorLoader();
        var generators = new List<ISourceGenerator>();
        foreach (var entry in analyzerPaths.EnumerateArray())
        {
            var analyzerPath = entry.GetString()!;
            loader.AddDependencyLocation(analyzerPath);
            var analyzer = new AnalyzerFileReference(analyzerPath, loader);
            analyzer.AnalyzerLoadFailed += (_, failure) => gaps.Add(new {
                reason = $"{id}: generator load failed: {failure.Message}"
            });
            generators.AddRange(analyzer.GetGenerators(LanguageNames.CSharp));
        }
        var additional = project.GetProperty("additional_files").EnumerateArray()
            .Select(x => (AdditionalText)new FileText(x.GetString()!)).ToArray();
        GeneratorDriver driver = CSharpGeneratorDriver.Create(
            generators, additional, options);
        driver = driver.RunGeneratorsAndUpdateCompilation(compilation, out var generated, out var generatorDiagnostics);
        compilation = (CSharpCompilation)generated;
        foreach (var diagnostic in generatorDiagnostics.Where(x => x.Severity == DiagnosticSeverity.Error))
            gaps.Add(new { reason = $"{id}: generator error: {diagnostic.GetMessage()}" });
        foreach (var tree in driver.GetRunResult().GeneratedTrees)
            generatedSources.Add(new {
                project = id, path = tree.FilePath,
                sha256 = Convert.ToHexString(SHA256.HashData(Encoding.UTF8.GetBytes(tree.GetText().ToString()))).ToLowerInvariant()
            });
    }
    foreach (var tree in compilation.SyntaxTrees) treeProjects[tree] = id;
    trees[id] = compilation.SyntaxTrees.ToArray();
    compilations[id] = compilation;
    visiting.Remove(id);
    return compilation;
}

if (workspaceMode)
{
    foreach (var group in definitions.Values.GroupBy(x => x.GetProperty("target_framework").GetString()!))
    {
        var properties = input.TryGetProperty("workspace_properties", out var suppliedProperties)
            ? suppliedProperties.EnumerateObject().ToDictionary(property => property.Name, property => property.Value.GetString()!)
            : new Dictionary<string, string>();
        properties["TargetFramework"] = group.Key;
        properties["BuildProjectReferences"] = "false";
        using var workspace = MSBuildWorkspace.Create(properties);
        workspace.WorkspaceFailed += (_, failure) => {
            if (failure.Diagnostic.Kind == WorkspaceDiagnosticKind.Failure)
                gaps.Add(new { reason = failure.Diagnostic.Message });
        };
        foreach (var definition in group)
        {
            var projectPath = definition.GetProperty("workspace_path").GetString()!;
            if (!workspace.CurrentSolution.Projects.Any(project =>
                string.Equals(project.FilePath, projectPath, StringComparison.OrdinalIgnoreCase)))
                await workspace.OpenProjectAsync(projectPath);
        }
        var solution = workspace.CurrentSolution;
        foreach (var project in solution.Projects)
        {
            foreach (var document in project.Documents)
                if (document.FilePath is { } physical &&
                    retained.Contains(CanonicalPath(physical)) &&
                    sources.TryGetValue(CanonicalPath(physical), out var source))
                    solution = solution.WithDocumentText(document.Id, SourceText.From(source, Encoding.UTF8));
        }
        foreach (var project in solution.Projects.Where(x => x.Language == LanguageNames.CSharp))
        {
            if (project.FilePath is null || !definitions.ContainsKey(CanonicalPath(project.FilePath)))
                continue;
            if (await project.GetCompilationAsync() is not CSharpCompilation compilation) continue;
            var definition = definitions[CanonicalPath(project.FilePath)];
            var isAnalyzerProject = solution.Projects.SelectMany(candidate => candidate.AnalyzerReferences)
                .OfType<AnalyzerFileReference>().Any(analyzer =>
                    string.Equals(Path.GetFileNameWithoutExtension(analyzer.FullPath),
                        compilation.AssemblyName, StringComparison.OrdinalIgnoreCase))
                || definitions.Values.Any(candidate =>
                    candidate.TryGetProperty("analyzers", out var analyzers)
                    && analyzers.EnumerateArray().Any(analyzer =>
                        string.Equals(Path.GetFileNameWithoutExtension(analyzer.GetString()),
                            compilation.AssemblyName, StringComparison.OrdinalIgnoreCase)));
            if (isAnalyzerProject && definition.GetProperty("target_framework").GetString() != group.Key)
                continue;
            // CoreCompile appends these SDK defaults after workspace design-time evaluation.
            compilation = compilation.WithOptions(compilation.Options.WithSpecificDiagnosticOptions(
                compilation.Options.SpecificDiagnosticOptions
                    .SetItem("CS1701", ReportDiagnostic.Suppress)
                    .SetItem("CS1702", ReportDiagnostic.Suppress)));
            if (!compilation.SyntaxTrees.Any(tree => retained.Contains(CanonicalPath(tree.FilePath))))
                continue;
            var id = CanonicalPath(project.FilePath!) + "::" + group.Key + "::" + project.Id;
            logicalProjects[id] = CanonicalPath(project.FilePath!);
            compilations[id] = compilation;
            trees[id] = compilation.SyntaxTrees.ToArray();
            compilerContexts.Add(new {
                project = logicalProjects[id], workspace_target_framework = group.Key,
                language_version = ((CSharpParseOptions)compilation.SyntaxTrees.First().Options).LanguageVersion.ToString(),
                defines = ((CSharpParseOptions)compilation.SyntaxTrees.First().Options).PreprocessorSymbolNames.Order(),
                assembly_name = compilation.AssemblyName,
                references = compilation.References.OfType<PortableExecutableReference>()
                    .Where(reference => reference.FilePath is not null)
                    .OrderBy(reference => reference.FilePath)
                    .Select(reference => new {
                        path = reference.FilePath,
                        sha256 = Convert.ToHexString(SHA256.HashData(File.ReadAllBytes(reference.FilePath!))).ToLowerInvariant()
                    }).ToArray(),
                project_references = compilation.References.OfType<CompilationReference>()
                    .Select(reference => reference.Compilation.AssemblyName).Order().ToArray()
            });
            foreach (var tree in compilation.SyntaxTrees.Where(tree => !retained.Contains(CanonicalPath(tree.FilePath))))
                generatedSources.Add(new {
                    project = logicalProjects[id], workspace_target_framework = group.Key, path = CanonicalPath(tree.FilePath),
                    sha256 = Convert.ToHexString(SHA256.HashData(Encoding.UTF8.GetBytes(tree.GetText().ToString()))).ToLowerInvariant()
                });
            foreach (var tree in compilation.SyntaxTrees)
                treeProjects[tree] = logicalProjects[id];
        }
    }
}
else
{
    foreach (var id in definitions.Keys.Order()) Build(id);
}
foreach (var (project, compilation) in compilations)
{
    foreach (var diagnostic in compilation.GetDiagnostics().Where(x => x.Severity == DiagnosticSeverity.Error))
    {
        var location = diagnostic.Location.GetLineSpan();
        var path = diagnostic.Location.IsInSource ? CanonicalPath(location.Path) : null;
        var detail = new {
            project, id = diagnostic.Id, reason = diagnostic.GetMessage(),
            path, line = diagnostic.Location.IsInSource ? location.StartLinePosition.Line + 1 : (int?)null
        };
        diagnostics.Add(detail);
        gaps.Add(new {
            reason = $"{project}: {diagnostic.Id}: {diagnostic.GetMessage()}",
            path = path is not null && retained.Contains(path) ? path : null
        });
    }
    foreach (var tree in trees[project])
    {
        var path = CanonicalPath(tree.FilePath);
        if (!retained.Contains(path)) continue;
        analyzed.Add(path);
        AddUser(fileModules, path, ProjectName(project));
        var model = compilation.GetSemanticModel(tree);
        foreach (var node in tree.GetRoot().DescendantNodes())
        {
            IMethodSymbol? symbol = node switch {
                BaseMethodDeclarationSyntax method when method.Body is not null || method.ExpressionBody is not null
                    => model.GetDeclaredSymbol(method),
                LocalFunctionStatementSyntax local when local.Body is not null || local.ExpressionBody is not null
                    => model.GetDeclaredSymbol(local),
                AccessorDeclarationSyntax accessor when accessor.Body is not null || accessor.ExpressionBody is not null
                    => model.GetDeclaredSymbol(accessor),
                PropertyDeclarationSyntax property when property.ExpressionBody is not null
                    => model.GetDeclaredSymbol(property)?.GetMethod,
                _ => null
            };
            if (symbol is null) continue;
            var id = ProjectName(project) + "::" + path + "::" + symbol.MethodKind + "::" + Signature(symbol);
            if (!contextUnitIds.Add((project, id)))
                throw new ArgumentException($"Duplicate callable identity within compiler context: {id}");
            units.TryAdd(id, new {
                unit_id = id, path, module_id = ProjectName(project), kind = "method"
            });
            methods[symbol.OriginalDefinition] = id;
            bodies.Add((project, node, id));
        }
    }
}

IMethodSymbol Canonical(IMethodSymbol symbol) =>
    (symbol.ReducedFrom ?? symbol).OriginalDefinition;

string Signature(IMethodSymbol symbol)
{
    var display = symbol.ToDisplayString(SymbolDisplayFormat.CSharpErrorMessageFormat);
    if (symbol.MethodKind != MethodKind.LocalFunction) return display;
    var declaration = symbol.DeclaringSyntaxReferences.Single().GetSyntax();
    var scope = declaration.Ancestors().TakeWhile(node =>
        node.Parent is not null &&
        node is not BaseMethodDeclarationSyntax and not LocalFunctionStatementSyntax
        and not AccessorDeclarationSyntax and not PropertyDeclarationSyntax);
    var path = scope.Reverse().Select(node =>
        node.Kind() + "[" + node.Parent!.ChildNodes()
            .Where(sibling => sibling.RawKind == node.RawKind)
            .TakeWhile(sibling => sibling != node).Count() + "]");
    var parent = symbol.ContainingSymbol is IMethodSymbol method
        ? Signature(method)
        : symbol.ContainingSymbol.ToDisplayString(SymbolDisplayFormat.CSharpErrorMessageFormat);
    return display + "::within:" + parent + "::scope:" + string.Join("/", path);
}

string? Target(IMethodSymbol symbol)
{
    var canonical = Canonical(symbol);
    if (methods.TryGetValue(canonical, out var id)) return id;
    if (canonical.PartialImplementationPart is { } implementation &&
        methods.TryGetValue(implementation.OriginalDefinition, out id)) return id;
    foreach (var location in canonical.Locations.Where(x => x.IsInSource))
    {
        if (!treeProjects.TryGetValue(location.SourceTree!, out var project)) continue;
        var candidate = project + "::" + CanonicalPath(location.SourceTree!.FilePath) + "::" + canonical.MethodKind + "::" + Signature(canonical);
        if (units.ContainsKey(candidate)) return candidate;
    }
    return null;
}

void AddUser(Dictionary<string, HashSet<string>> inventory, string resource, string user)
{
    if (!inventory.TryGetValue(resource, out var users))
        inventory[resource] = users = new HashSet<string>();
    users.Add(user);
}

void SymbolReferences(ISymbol? symbol, string path, string? callable, IOperation? operation)
{
    if (symbol is IAliasSymbol alias) symbol = alias.Target;
    if (symbol is null or INamespaceSymbol) return;
    foreach (var location in symbol.Locations.Where(x => x.IsInSource))
    {
        var targetPath = CanonicalPath(location.SourceTree!.FilePath);
        if (retained.Contains(targetPath) && targetPath != path)
            fileDependencies.Add((path, targetPath));
    }
    if (symbol is IMethodSymbol method && callable is not null && Target(method) is { } target)
        dependencies.Add((callable, target));
    if (symbol is IPropertySymbol property && callable is not null &&
        operation is IPropertyReferenceOperation propertyReference)
    {
        var writeOnly = operation.Parent is ISimpleAssignmentOperation assignment &&
            assignment.Target == propertyReference;
        var readWrite = operation.Parent is ICompoundAssignmentOperation compound &&
            compound.Target == propertyReference ||
            operation.Parent is IIncrementOrDecrementOperation increment &&
            increment.Target == propertyReference;
        var accessors = writeOnly ? new[] { property.SetMethod } :
            readWrite ? new[] { property.GetMethod, property.SetMethod } : new[] { property.GetMethod };
        foreach (var accessor in accessors)
            if (accessor is not null && Target(accessor) is { } accessorTarget)
                dependencies.Add((callable, accessorTarget));
    }
    if (symbol is IFieldSymbol field && field.Locations.Any(x => x.IsInSource))
    {
        var origin = field.Locations.First(x => x.IsInSource).SourceTree!;
        var owner = treeProjects[origin];
        var resource = owner + "::" +
            field.OriginalDefinition.ToDisplayString(SymbolDisplayFormat.CSharpErrorMessageFormat);
        AddUser(fileFieldUsers, resource, path);
        if (callable is not null) AddUser(fieldUsers, resource, callable);
    }
}

foreach (var (project, compilation) in compilations)
{
    foreach (var tree in trees[project])
    {
        var path = CanonicalPath(tree.FilePath);
        if (!retained.Contains(path)) continue;
        var model = compilation.GetSemanticModel(tree);
        var localBodies = bodies.Where(x => x.Project == project && x.Node.SyntaxTree == tree)
            .ToDictionary(x => x.Node, x => x.Id);
        foreach (var node in tree.GetRoot().DescendantNodes())
        {
            var owner = node.AncestorsAndSelf().FirstOrDefault(localBodies.ContainsKey);
            var callable = owner is null ? null : localBodies[owner];
            if (node is IdentifierNameSyntax or GenericNameSyntax or InvocationExpressionSyntax
                or ObjectCreationExpressionSyntax or ImplicitObjectCreationExpressionSyntax
                or MemberAccessExpressionSyntax or ConstructorInitializerSyntax)
            {
                var info = model.GetSymbolInfo(node);
                SymbolReferences(info.Symbol, path, callable, model.GetOperation(node));
                if (node is InvocationExpressionSyntax && model.GetOperation(node) is IDynamicInvocationOperation)
                    gaps.Add(new {
                        reason = "Dynamic invocation has no statically resolved target.",
                        path, source = callable
                    });
                if (node is InvocationExpressionSyntax && model.GetOperation(node) is IFunctionPointerInvocationOperation)
                    gaps.Add(new {
                        reason = "Function pointer invocation has no statically resolved target.",
                        path, source = callable
                    });
            }
        }
    }
}
foreach (var path in retained.Except(analyzed))
    gaps.Add(new { reason = "Retained source has no compiler project context.", path });
var roslyn = typeof(CSharpCompilation).Assembly;
Console.Write(JsonSerializer.Serialize(new {
    instrument = new {
        name = "Microsoft.CodeAnalysis.CSharp-static-symbol-dependencies",
        version = roslyn.GetName().Version!.ToString(),
        sha256 = Convert.ToHexString(SHA256.HashData(File.ReadAllBytes(roslyn.Location))).ToLowerInvariant()
    },
    identity_strategy = "project-source-path-compiler-signature-lexical-scope-v2",
    analyzed_files = analyzed.Order(),
    file_modules = fileModules.OrderBy(entry => entry.Key)
        .ToDictionary(entry => entry.Key, entry => entry.Value.Order().ToArray()),
    units = units.OrderBy(x => x.Key).Select(x => x.Value),
    dependencies = dependencies.OrderBy(x => x.Source).ThenBy(x => x.Target)
        .Select(x => new { source = x.Source, target = x.Target }),
    shared_resources = fieldUsers.OrderBy(x => x.Key)
        .Select(x => new { resource_id = x.Key, users = x.Value.Order() }),
    file_dependencies = fileDependencies.OrderBy(x => x.Source).ThenBy(x => x.Target)
        .Select(x => new { source = x.Source, target = x.Target }),
    file_resources = fileFieldUsers.OrderBy(x => x.Key)
        .Select(x => new { resource_id = x.Key, users = x.Value.Order() }),
    diagnostics,
    generated_sources = generatedSources,
    compiler_contexts = compilerContexts,
    gaps
}));

sealed class FileText(string path) : AdditionalText
{
    public override string Path => path;
    public override Microsoft.CodeAnalysis.Text.SourceText GetText(CancellationToken cancellationToken = default) =>
        Microsoft.CodeAnalysis.Text.SourceText.From(File.ReadAllText(path));
}

sealed class GeneratorLoader : IAnalyzerAssemblyLoader
{
    readonly HashSet<string> directories = new();
    public GeneratorLoader() => AssemblyLoadContext.Default.Resolving += Resolve;
    public void AddDependencyLocation(string path) => directories.Add(System.IO.Path.GetDirectoryName(path)!);
    public Assembly LoadFromPath(string path) => Assembly.LoadFrom(path);
    Assembly? Resolve(AssemblyLoadContext context, AssemblyName name)
    {
        foreach (var directory in directories)
        {
            var path = System.IO.Path.Combine(directory, name.Name + ".dll");
            if (File.Exists(path)) return context.LoadFromAssemblyPath(path);
        }
        return null;
    }
}
