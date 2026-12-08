import com.sun.source.tree.*;
import com.sun.source.util.*;
import java.io.*;
import java.nio.charset.StandardCharsets;
import java.nio.file.*;
import java.util.*;
import javax.lang.model.element.*;
import javax.lang.model.type.TypeKind;
import javax.lang.model.util.*;
import javax.tools.*;

/** Compiler-bound static source graph. No runtime dispatch or reflection inference. */
public final class DependencyParser {
    static final class Source {
        final String path, module;
        final boolean retained, targetRetained;
        Source(String path, String module, boolean retained, boolean targetRetained) {
            this.path = path; this.module = module; this.retained = retained;
            this.targetRetained = targetRetained;
        }
    }
    final Map<String, Source> sources = new HashMap<>();
    final Map<Element, Source> elementSources = new HashMap<>();
    final Map<Element, String> callables = new HashMap<>();
    final Map<String, Object> units = new TreeMap<>();
    final Set<String> dependencies = new TreeSet<>(), fileDependencies = new TreeSet<>();
    final Map<String, Set<String>> resources = new TreeMap<>(), fileResources = new TreeMap<>();
    final List<Object> gaps = new ArrayList<>(), diagnostics = new ArrayList<>();
    final Set<String> analyzed = new TreeSet<>();
    final Set<Tree> declarations = Collections.newSetFromMap(new IdentityHashMap<Tree, Boolean>());
    Trees trees;
    Elements elements;
    Types types;

    static Map<String, Object> object(Object... pairs) {
        Map<String, Object> result = new LinkedHashMap<>();
        for (int i = 0; i < pairs.length; i += 2) result.put((String)pairs[i], pairs[i + 1]);
        return result;
    }
    static String key(JavaFileObject file) {
        return Paths.get(file.toUri()).toAbsolutePath().normalize().toString();
    }
    Source source(Element element) {
        if (elementSources.containsKey(element)) return elementSources.get(element);
        TreePath path = trees.getPath(element);
        Source result = path == null ? null : sources.get(key(path.getCompilationUnit().getSourceFile()));
        elementSources.put(element, result);
        return result;
    }
    String owner(Element element) {
        while (element != null && !(element instanceof TypeElement)) element = element.getEnclosingElement();
        return element == null ? "<no-type>" : elements.getBinaryName((TypeElement)element).toString();
    }
    String signature(ExecutableElement method) {
        StringJoiner parameters = new StringJoiner(",");
        for (VariableElement parameter : method.getParameters()) {
            parameters.add(types.erasure(parameter.asType()).toString());
        }
        return owner(method) + "#" + method.getSimpleName() + "(" + parameters + ")";
    }
    String resource(Element field) {
        Source src = source(field);
        String prefix = src == null ? "external" : src.module + "|" + src.path;
        return prefix + "|" + owner(field) + "#" + field.getSimpleName()
            + ":" + types.erasure(field.asType());
    }
    void reference(Element element, Source src, String callable) {
        if (element == null) return;
        ElementKind kind = element.getKind();
        if (!(element instanceof TypeElement) && kind != ElementKind.FIELD
                && kind != ElementKind.ENUM_CONSTANT && !(element instanceof ExecutableElement)) return;
        Source target = source(element);
        if (target != null && target.targetRetained && !src.path.equals(target.path)) {
            fileDependencies.add(src.path + "\t" + target.path);
        }
        String targetCallable = callables.get(element);
        if (callable != null && targetCallable != null && !callable.equals(targetCallable)) {
            dependencies.add(callable + "\t" + targetCallable);
        }
        if (kind == ElementKind.FIELD || kind == ElementKind.ENUM_CONSTANT) {
            String id = resource(element);
            fileResources.computeIfAbsent(id, unused -> new TreeSet<>()).add(src.path);
            if (callable != null) resources.computeIfAbsent(id, unused -> new TreeSet<>()).add(callable);
        }
    }
    void unresolved(Source src, String callable, Tree tree) {
        Map<String, Object> gap = object("reason", "Unresolved compiler symbol at " + tree.getKind(), "path", src.path);
        if (callable != null) gap.put("source", callable);
        gaps.add(gap);
    }
    void run(Path manifest, List<String> options) throws Exception {
        List<File> files = new ArrayList<>();
        for (String line : Files.readAllLines(manifest, StandardCharsets.UTF_8)) {
            String[] fields = line.split("\t", -1);
            if (fields.length != 5) throw new IllegalArgumentException("Manifest requires absolute-path, canonical-path, module, retained, target-retained");
            File file = new File(fields[0]).getAbsoluteFile();
            if (sources.put(file.toPath().normalize().toString(),
                    new Source(fields[1], fields[2], Boolean.parseBoolean(fields[3]), Boolean.parseBoolean(fields[4]))) != null) {
                throw new IllegalArgumentException("Duplicate source path");
            }
            files.add(file);
        }
        JavaCompiler compiler = ToolProvider.getSystemJavaCompiler();
        if (compiler == null) throw new IllegalStateException("A native JDK is required");
        DiagnosticCollector<JavaFileObject> collector = new DiagnosticCollector<>();
        try (StandardJavaFileManager manager = compiler.getStandardFileManager(collector, Locale.ROOT, StandardCharsets.UTF_8)) {
            JavacTask task = (JavacTask)compiler.getTask(new StringWriter(), manager, collector, options, null,
                    manager.getJavaFileObjectsFromFiles(files));
            trees = Trees.instance(task); elements = task.getElements(); types = task.getTypes();
            List<CompilationUnitTree> parsed = new ArrayList<>();
            for (CompilationUnitTree unit : task.parse()) {
                parsed.add(unit);
                new TreeScanner<Void, Void>() {
                    @Override public Void visitMethod(MethodTree node, Void ignored) {
                        declarations.add(node);
                        return super.visitMethod(node, ignored);
                    }
                }.scan(unit, null);
            }
            try {
                task.analyze();
            } catch (Exception exception) {
                gaps.add(object("reason", "Compiler analysis failed: " + exception));
            }
            for (Diagnostic<? extends JavaFileObject> diagnostic : collector.getDiagnostics()) {
                Source src = diagnostic.getSource() == null ? null : sources.get(key(diagnostic.getSource()));
                Map<String, Object> record = object("kind", diagnostic.getKind().name(),
                        "code", diagnostic.getCode(), "message", diagnostic.getMessage(Locale.ROOT),
                        "line", diagnostic.getLineNumber(), "column", diagnostic.getColumnNumber());
                if (src != null) record.put("path", src.path);
                diagnostics.add(record);
                if (diagnostic.getKind() == Diagnostic.Kind.ERROR) {
                    Map<String, Object> gap = object("reason", "Compiler error: " + diagnostic.getCode() + ": " + diagnostic.getMessage(Locale.ROOT));
                    if (src != null && src.retained) gap.put("path", src.path);
                    gaps.add(gap);
                }
            }
            for (CompilationUnitTree unit : parsed) {
                Source src = sources.get(key(unit.getSourceFile()));
                if (!src.targetRetained) continue;
                if (src.retained) analyzed.add(src.path);
                new TreePathScanner<Void, Void>() {
                    @Override public Void visitMethod(MethodTree node, Void ignored) {
                        Element element = trees.getElement(getCurrentPath());
                        if (declarations.contains(node) && element instanceof ExecutableElement) {
                            String id = src.module + "|" + src.path + "|" + signature((ExecutableElement)element);
                            callables.put(element, id);
                            if (units.put(id, object("unit_id", id, "kind", "method", "path", src.path, "module_id", src.module)) != null) {
                                gaps.add(object("reason", "Duplicate compiler callable identity: " + id, "path", src.path));
                            }
                        }
                        return super.visitMethod(node, ignored);
                    }
                }.scan(unit, null);
            }
            for (CompilationUnitTree unit : parsed) {
                Source src = sources.get(key(unit.getSourceFile()));
                if (!src.retained) continue;
                new TreePathScanner<Void, Void>() {
                    String callable;
                    @Override public Void visitMethod(MethodTree node, Void ignored) {
                        String old = callable;
                        callable = callables.get(trees.getElement(getCurrentPath()));
                        Void result = super.visitMethod(node, ignored);
                        callable = old;
                        return result;
                    }
                    @Override public Void visitClass(ClassTree node, Void ignored) {
                        String old = callable;
                        callable = null;
                        Void result = super.visitClass(node, ignored);
                        callable = old;
                        return result;
                    }
                    @Override public Void visitIdentifier(IdentifierTree node, Void ignored) {
                        reference(trees.getElement(getCurrentPath()), src, callable);
                        return super.visitIdentifier(node, ignored);
                    }
                    @Override public Void visitMemberSelect(MemberSelectTree node, Void ignored) {
                        reference(trees.getElement(getCurrentPath()), src, callable);
                        return super.visitMemberSelect(node, ignored);
                    }
                    @Override public Void visitNewClass(NewClassTree node, Void ignored) {
                        Element element = trees.getElement(getCurrentPath());
                        if (element == null || element.asType().getKind() == TypeKind.ERROR) unresolved(src, callable, node);
                        else reference(element, src, callable);
                        return super.visitNewClass(node, ignored);
                    }
                    @Override public Void visitMethodInvocation(MethodInvocationTree node, Void ignored) {
                        Element element = trees.getElement(new TreePath(getCurrentPath(), node.getMethodSelect()));
                        if (!(element instanceof ExecutableElement)) unresolved(src, callable, node);
                        else reference(element, src, callable);
                        return super.visitMethodInvocation(node, ignored);
                    }
                    @Override public Void visitMemberReference(MemberReferenceTree node, Void ignored) {
                        Element element = trees.getElement(getCurrentPath());
                        if (!(element instanceof ExecutableElement)) unresolved(src, callable, node);
                        else reference(element, src, callable);
                        return super.visitMemberReference(node, ignored);
                    }
                }.scan(unit, null);
            }
        }
    }
    static List<Object> links(Set<String> pairs) {
        List<Object> result = new ArrayList<>();
        for (String pair : pairs) {
            String[] fields = pair.split("\t");
            result.add(object("source", fields[0], "target", fields[1]));
        }
        return result;
    }
    static List<Object> shared(Map<String, Set<String>> resources) {
        List<Object> result = new ArrayList<>();
        for (Map.Entry<String, Set<String>> entry : resources.entrySet()) {
            result.add(object("resource_id", entry.getKey(), "users", entry.getValue()));
        }
        return result;
    }
    static String json(Object value) {
        if (value == null) return "null";
        if (value instanceof String) {
            StringBuilder out = new StringBuilder("\"");
            for (char ch : ((String)value).toCharArray()) {
                if (ch == '\"' || ch == '\\') out.append('\\').append(ch);
                else if (ch < 32) out.append(String.format(Locale.ROOT, "\\u%04x", (int)ch));
                else out.append(ch);
            }
            return out.append('\"').toString();
        }
        if (value instanceof Map) {
            StringJoiner out = new StringJoiner(",", "{", "}");
            for (Object raw : ((Map<?, ?>)value).entrySet()) {
                Map.Entry<?, ?> entry = (Map.Entry<?, ?>)raw;
                out.add(json(entry.getKey()) + ":" + json(entry.getValue()));
            }
            return out.toString();
        }
        if (value instanceof Iterable) {
            StringJoiner out = new StringJoiner(",", "[", "]");
            for (Object item : (Iterable<?>)value) out.add(json(item));
            return out.toString();
        }
        return value.toString();
    }
    public static void main(String[] args) throws Exception {
        DependencyParser parser = new DependencyParser();
        List<String> options = new ArrayList<>(Arrays.asList("-proc:none", "-implicit:none", "-encoding", "UTF-8", "-Xmaxerrs", "10000"));
        options.addAll(Arrays.asList(args).subList(2, args.length));
        parser.run(Paths.get(args[0]), options);
        Map<String, Object> result = object("version", "javac-dependencies-v1",
                "compiler_version", System.getProperty("java.version"), "compiler_options", options,
                "scope", "Explicit source methods/constructors; lambda bodies belong to enclosing methods. Static compiler targets only, not virtual runtime overrides or reflective targets. Context/binary targets are excluded from retained dependency endpoints; resolved field resources may be external.",
                "coverage", parser.gaps.isEmpty() ? "complete" : "unavailable",
                "units", parser.units.values(), "dependencies", links(parser.dependencies),
                "shared_resources", shared(parser.resources), "file_dependencies", links(parser.fileDependencies),
                "file_resources", shared(parser.fileResources), "analyzed_files", parser.analyzed,
                "gaps", parser.gaps, "diagnostics", parser.diagnostics);
        Files.write(Paths.get(args[1]), json(result).getBytes(StandardCharsets.UTF_8));
    }
}
