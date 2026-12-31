<?php
declare(strict_types=1);
namespace Bitrix\Main\Config {
    final class Option {
        public static $store=[];
        public static function get($m,$k,$d=''){return self::$store[$m][$k]??$d;}
        public static function set($m,$k,$v){self::$store[$m][$k]=$v;}
    }
}
namespace {
    use Atlant\Deploy\UpdateControl;
    require __DIR__.'/../bitrix/UpdateControl.php';
    function bitrix_sessid_post(){return '<input name="sessid" value="fixture">';}
    function check($ok,$label){if(!$ok)throw new RuntimeException($label);}
    function render($token){ob_start();UpdateControl::render('fixture.module','dansury/fixture',$token,'/admin');return ob_get_clean();}
    $USER=new class {public $admin=false;public function IsAdmin(){return $this->admin;}};
    $token='github_pat_fixture_SECRET';
    check(render($token)==='','non-admin hidden');
    $USER->admin=true; $_SESSION=[];
    $html=render('');
    check(strpos($html,'Получить GitHub-токен')!==false && strpos($html,'Обновить модуль')===false,'missing token');
    check(strpos($html,'target_name=dansury')!==false && strpos($html,'contents=read')!==false && strpos($html,'expires_in=none')!==false,'scoped official token link');
    $html=render($token);
    check(strpos($html,'Обновить модуль')!==false && strpos($html,'Получить GitHub-токен')===false && strpos($html,$token)===false,'ready token without disclosure');
    check(UpdateControl::classify(401,'','')==='invalid','401');check(UpdateControl::classify(404,'','')==='invalid','404');
    check(UpdateControl::classify(403,'0','{"message":"Resource not accessible"}')==='unavailable','rate limit not invalid');
    check(UpdateControl::classify(403,'20','{"message":"Resource not accessible by personal access token"}')==='invalid','permission denied');
    check(UpdateControl::classify(503,'','')==='unavailable','outage');
    UpdateControl::record('fixture.module',$token,'invalid');
    check(strpos(render($token),'Получить GitHub-токен')!==false,'rejected -> get token');
    UpdateControl::record('fixture.module',$token,'unavailable');
    check(!UpdateControl::ready('fixture.module',$token),'transient cannot erase prior rejection');
    $new='github_pat_NEW_fixture';UpdateControl::record('fixture.module',$new,'ok');
    check(UpdateControl::ready('fixture.module',$new),'valid replacement -> update');
    echo "Unified update control: OK\n";
}
